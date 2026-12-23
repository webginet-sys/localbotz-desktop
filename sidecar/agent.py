"""Agent loop — a session run that can call tools.

A run is a state machine the frontend polls:

    POST /runs                  start a run (message + model + permission mode)
    GET  /runs/<id>             the run state: steps, live text, pending approval
    POST /runs/<id>/approve     answer an approval card (once / always / deny)
    POST /runs/<id>/stop        stop between steps (Ctrl+.)
    POST /runs/<id>/continue    resume after the step cap

The loop: call the model with the tool list → if it asks for a tool,
check the permission mode (and the denylist + workspace guard first —
a refused tool never asks), wait for the user's approval when one is
needed, run the tool, feed the result back, repeat until the model
answers or the step cap is reached.

Model support:
  * Ollama — native tool calling (the `tools` parameter); a model that
    answers with a fenced JSON tool call instead is understood too.
  * AirLLM — prompt-based: the tool list + JSON format go in the system
    prompt, and the reply is parsed for a tool call.
  * Creator Hub aliases (hub:hub-cheap/fast/quality) and legacy
    cloud:<provider> picks — routed through the merged Creator Hub
    sidecar (official provider APIs, load balancing, failover);
    OpenAI-style tool calling, fenced-JSON understood too.

Runs live in memory; what the user sees (messages + tool steps) is
persisted in the SQLite messages table, so chat history survives a
restart even though a waiting run does not.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid

import tools as tools_mod
from tools import ToolError, format_tool_result

DEFAULT_MAX_STEPS = 10
MAX_STEPS_LIMIT = 25
MAX_TOOL_ERRORS = 3
APPROVAL_TIMEOUT = 600  # seconds a run waits for the user to answer


class RunError(Exception):
    """The run cannot continue (model unreachable, no model, ...).
    The message is plain words for the user."""


def _public(run: dict) -> dict:
    return {
        "run_id": run["run_id"],
        "session_id": run["session_id"],
        "model": run["model"],
        "status": run["status"],
        "steps": list(run["steps"]),
        "current_text": run["current_text"],
        "current_plan": run["current_plan"],
        "pending_approval": run["pending_approval"],
        "final_reply": run["final_reply"],
        "tokens": run["tokens"],
        "error": run["error"],
        "step_count": run["step_count"],
        "max_steps": run["max_steps"],
        "stopped": run["stopped"],
        "capped": run["capped"],
    }


class RunManager:
    def __init__(self, sidecar):
        self.sidecar = sidecar
        self.runs: dict[str, dict] = {}
        self._lock = threading.Lock()

    # -- lifecycle -----------------------------------------------------
    def start_run(self, session_id: str, message: str, model: str,
                  permission_mode: str, max_steps: int) -> dict:
        with self._lock:
            for r in self.runs.values():
                if (r["session_id"] == session_id
                        and r["status"] in ("running", "waiting_approval")):
                    raise RunError("This session already has a run going — wait for it, or stop it first.")
        run = {
            "run_id": "run_" + uuid.uuid4().hex[:12],
            "session_id": session_id,
            "model": model,
            "permission_mode": permission_mode,
            "max_steps": max(1, min(int(max_steps or DEFAULT_MAX_STEPS), MAX_STEPS_LIMIT)),
            "status": "running",
            "steps": [],
            "current_text": "",
            "current_plan": "",
            "pending_approval": None,
            "final_reply": "",
            "tokens": 0,
            "error": "",
            "step_count": 0,
            "stopped": False,
            "capped": False,
            "tool_errors": 0,
            "transcript": [],
            "_stop": threading.Event(),
            "_approval": threading.Event(),
            "_approval_decision": None,
            "_thread": None,
            "created_at": int(time.time()),
        }
        with self._lock:
            self.runs[run["run_id"]] = run
        thread = threading.Thread(target=self._run_loop, args=(run,),
                                  daemon=True)
        run["_thread"] = thread
        thread.start()
        return _public(run)

    def get_run(self, run_id: str) -> dict | None:
        with self._lock:
            run = self.runs.get(run_id)
        return _public(run) if run else None

    def approve(self, run_id: str, decision: str) -> dict:
        with self._lock:
            run = self.runs.get(run_id)
        if not run:
            raise RunError("No such run.")
        if run["status"] != "waiting_approval" or not run["pending_approval"]:
            raise RunError("That run is not waiting for approval.")
        if decision not in ("once", "always", "deny"):
            raise RunError("Approve with once, always or deny.")
        run["_approval_decision"] = decision
        run["_approval"].set()
        return _public(run)

    def stop(self, run_id: str) -> dict:
        with self._lock:
            run = self.runs.get(run_id)
        if not run:
            raise RunError("No such run.")
        run["_stop"].set()
        if run["model"].startswith("airllm:"):
            # AirLLM generation is one atomic call — this only takes
            # effect once it finishes (see the AirLLM provider).
            try:
                self.sidecar.airllm_provider().request_stop()
            except Exception:
                pass
        if run["status"] == "waiting_approval":
            # A stopped wait counts as a denial of the pending tool.
            run["_approval_decision"] = "deny"
            run["_approval"].set()
        return _public(run)

    def stop_all(self) -> dict:
        """Emergency stop: stop every active run now."""
        with self._lock:
            runs = list(self.runs.values())
        stopped = 0
        for run in runs:
            if run["status"] in ("running", "waiting_approval"):
                run["_stop"].set()
                if run["status"] == "waiting_approval":
                    run["_approval_decision"] = "deny"
                    run["_approval"].set()
                stopped += 1
        return {"stopped_runs": stopped}

    def continue_run(self, run_id: str) -> dict:
        with self._lock:
            run = self.runs.get(run_id)
        if not run:
            raise RunError("No such run.")
        if run["status"] != "capped":
            raise RunError("Only a run that hit the step cap can be continued.")
        run["status"] = "running"
        run["capped"] = False
        run["step_count"] = 0
        run["tool_errors"] = 0
        # A nudge, in memory only — never persisted as a user message.
        run["transcript"].append(
            {"role": "user",
             "content": "Please continue the task from where you stopped."})
        thread = threading.Thread(target=self._run_loop, args=(run,),
                                  daemon=True)
        run["_thread"] = thread
        thread.start()
        return _public(run)

    # -- the loop ------------------------------------------------------
    def _run_loop(self, run: dict) -> None:
        sidecar = self.sidecar
        try:
            # Resolve the model once: "app-default" becomes the real
            # model name (qwen2.5:0.5b, airllm:Qwen/...), which is what
            # gets persisted on messages and in Usage — the picked name
            # ("app-default") is only the user's choice.
            provider, name = self._resolve_model(run)
            run["_provider"] = provider
            run["_model_name"] = name
            run["resolved_model"] = (
                name if provider == "ollama" else f"{provider}:{name}")
            self._build_transcript(run)
            while run["step_count"] < run["max_steps"]:
                if run["_stop"].is_set():
                    self._finish_stopped(run)
                    return
                text, tool_calls, tokens = self._model_call(run)
                run["tokens"] += tokens
                if not tool_calls:
                    run["final_reply"] = text
                    run["current_text"] = ""
                    sidecar.add_message(run["session_id"], "assistant", text,
                                        model=run.get("resolved_model") or "", tokens=run["tokens"],
                                        stopped=run["_stop"].is_set())
                    if run["tokens"]:
                        sidecar.record_usage(run["resolved_model"], run["tokens"], kind="chat")
                    run["status"] = "stopped" if run["_stop"].is_set() else "done"
                    run["stopped"] = run["_stop"].is_set()
                    return
                # The model asked for tools. The plan/intent text that
                # came with the call is shown above the steps.
                run["current_plan"] = (text or "").strip()
                run["current_text"] = ""
                # Keep the request in the transcript, so the next turn
                # knows what it asked for (Ollama wants the native
                # tool_calls shape; AirLLM gets the plain reply).
                if run["model"].startswith(("airllm:", "hub:", "cloud:")):
                    run["transcript"].append({"role": "assistant", "content": text})
                else:
                    run["transcript"].append({
                        "role": "assistant", "content": text,
                        "tool_calls": [{"function": {"name": c["name"],
                                                     "arguments": c["arguments"]}}
                                       for c in tool_calls]})
                for call in tool_calls:
                    if run["step_count"] >= run["max_steps"]:
                        break
                    if run["_stop"].is_set():
                        self._finish_stopped(run)
                        return
                    self._run_one_tool(run, call)
                    if run["status"] in ("stopped", "error"):
                        return
                    if run["tool_errors"] >= MAX_TOOL_ERRORS:
                        msg = ("I kept getting tool errors, so I stopped — "
                               "check the steps above and try again in plainer words.")
                        run["final_reply"] = msg
                        sidecar.add_message(run["session_id"], "assistant", msg,
                                            model=run.get("resolved_model") or "", tokens=run["tokens"])
                        run["status"] = "done"
                        return
            # Step cap reached.
            run["capped"] = True
            run["status"] = "capped"
            msg = (f"I stopped after {run['max_steps']} steps — ask me to "
                   "continue.")
            run["final_reply"] = msg
            sidecar.add_message(run["session_id"], "assistant", msg,
                                model=run.get("resolved_model") or "", tokens=run["tokens"])
        except RunError as e:
            run["status"] = "error"
            run["error"] = str(e)
            sidecar.add_message(run["session_id"], "assistant",
                                f"The run failed: {e}", model=run.get("resolved_model") or "",
                                tokens=run["tokens"])
        except Exception as e:  # never leave a run hanging
            run["status"] = "error"
            run["error"] = f"Unexpected error: {e}"
            try:
                sidecar.add_message(run["session_id"], "assistant",
                                    f"The run failed: {e}", model=run.get("resolved_model") or "",
                                    tokens=run["tokens"])
            except Exception:
                pass

    def _finish_stopped(self, run: dict) -> None:
        sidecar = self.sidecar
        run["stopped"] = True
        run["status"] = "stopped"
        partial = (run["current_text"] or "").strip()
        if partial:
            sidecar.add_message(run["session_id"], "assistant", partial,
                                model=run.get("resolved_model") or "", tokens=run["tokens"],
                                stopped=True)

    def _build_transcript(self, run: dict) -> None:
        """System prompt + the session's recent history, as the model
        sees it. Tool steps already persisted become tool messages so
        the model remembers what it did."""
        sidecar = self.sidecar
        transcript: list[dict] = []
        instructions = str(sidecar.get_settings().get("globalInstructions") or "").strip()
        if instructions:
            transcript.append({"role": "system", "content": instructions[:4000]})
        session = sidecar.get_session(run["session_id"]) or {"messages": []}
        # Agent Memory recall: inject relevant memories into the
        # system prompt and record which ones were used on the run.
        run["memories_used"] = []
        try:
            last_user = next(
                (str(m.get("content") or "")
                 for m in reversed(session.get("messages") or [])
                 if m.get("role") == "user"), "")
            if last_user and hasattr(sidecar, "agent_memory"):
                recalled = sidecar.agent_memory().recall(
                    last_user, scopes=["user", "team"])
                if recalled.get("prompt_block"):
                    transcript.append({
                        "role": "system",
                        "content": recalled["prompt_block"][:4000]})
                    run["memories_used"] = [{
                        "id": m["id"], "title": m["title"],
                        "kind": m["kind"], "scope": m["scope"],
                    } for m in recalled["memories"]]
        except Exception:
            run["memories_used"] = []  # recall never breaks a run
        messages = session.get("messages") or []
        # System messages (a bot's standing instructions, a continued
        # session's summary) always reach the model, even in a chat
        # longer than the 20-message window below.
        for m in messages:
            if m["role"] == "system":
                transcript.append({"role": "system",
                                   "content": str(m["content"] or "")[:4000]})
        for m in [m for m in messages if m["role"] != "system"][-20:]:
            role = m["role"]
            content = str(m["content"] or "")[:4000]
            if role == "tool":
                try:
                    step = json.loads(content)
                    text = (f"Tool {step.get('tool')} "
                            f"({step.get('outcome')}): {step.get('result', '')[:2000]}")
                except Exception:
                    text = content
                # Ollama understands role "tool"; AirLLM's chat template
                # does not, so it gets a plain user message instead.
                if run["model"].startswith("airllm:"):
                    transcript.append({"role": "user", "content": text})
                else:
                    transcript.append({"role": "tool", "content": text})
            elif role in ("user", "assistant", "system"):
                transcript.append({"role": role, "content": content})
        # The user's message for this run is already persisted by the
        # handler before the run starts, so it is in the history above.
        run["transcript"] = transcript

    # -- model calls ---------------------------------------------------
    def _resolve_model(self, run: dict) -> tuple[str, str]:
        """Returns (provider, model_name). provider is 'ollama' or
        'airllm' or 'hub'. Raises RunError for missing models."""
        picked = run["model"]
        if picked.startswith("hub:"):
            alias = picked[len("hub:"):].strip() or "hub-cheap"
            return "hub", alias
        if picked.startswith("cloud:"):
            # Legacy provider pick: the hub alias decides the actual
            # provider/model (admin routes in the Hub dashboard).
            return "hub", "hub-quality"
        if picked.startswith("airllm:"):
            name = picked[len("airllm:"):]
            if not name:
                raise RunError("Pick an AirLLM model first — download one in Settings → Models.")
            return "airllm", name
        name = picked[len("ollama:"):] if picked.startswith("ollama:") else picked
        if name in ("app-default", "auto"):
            # "auto" is the bot smart-routing alias (milestone 5): same
            # local-default resolution as app-default. There is no
            # premium routing in this app, so both resolve identically.
            resolved = self.sidecar.resolve_app_default()
            if not resolved:
                st = self.sidecar.ollama_status()
                if not st["running"]:
                    raise RunError(
                        "Ollama is not running on this computer. Start Ollama, "
                        "or pull a model in Settings → Models.")
                raise RunError("No local model is installed yet. Pull one in Settings → Models.")
            name = resolved
        return "ollama", name

    def _model_call(self, run: dict) -> tuple[str, list[dict], int]:
        """One model turn. Returns (text, tool_calls, tokens).
        tool_calls is a list of {name, arguments}. The model was
        resolved once when the run started (see _run_loop)."""
        provider = run["_provider"]
        name = run["_model_name"]
        if provider == "ollama":
            return self._ollama_call(run, name)
        if provider == "hub":
            return self._hub_call(run, name)
        return self._airllm_call(run, name)

    def _hub_call(self, run: dict, alias: str) -> tuple[str, list[dict], int]:
        import hub_client

        transcript = []
        for msg in run["transcript"]:
            role = msg.get("role")
            if role == "tool":
                # OpenAI tool results need tool_call_id; the hub
                # providers accept the result as a user turn instead.
                transcript.append({"role": "user",
                                   "content": f"Tool result: {msg.get('content', '')}"})
            elif role in ("user", "assistant", "system"):
                transcript.append({"role": role, "content": msg.get("content", "")})
        try:
            text, tool_calls, tokens = hub_client.chat_stream(
                self.sidecar, alias, transcript,
                tools_mod.ollama_tool_schemas(
                    tools_mod.enabled_tool_names(self.sidecar)),
                on_text=lambda t: run.__setitem__("current_text", t),
                should_stop=lambda: run["_stop"].is_set())
        except hub_client.HubError as e:
            raise RunError(str(e))
        if not tool_calls:
            parsed = _parse_fenced_tool_call(text)
            if parsed:
                tool_calls = parsed
                text = _strip_fenced_json(text)
        return text, tool_calls, tokens

    def _ollama_call(self, run: dict, model: str) -> tuple[str, list[dict], int]:
        import urllib.error
        import urllib.request

        transcript = list(run["transcript"])
        body = {"model": model, "messages": transcript, "stream": True,
                "tools": tools_mod.ollama_tool_schemas(
                    tools_mod.enabled_tool_names(self.sidecar))}
        try:
            req = urllib.request.Request(
                self.sidecar.ollama_url() + "/api/chat", method="POST",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"})
            upstream = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read() or b"{}")
            except Exception:
                detail = {}
            raise RunError(detail.get("error")
                           or f"Ollama refused the chat (HTTP {e.code}). Is '{model}' installed?")
        except Exception as e:
            raise RunError(f"Could not reach Ollama: {e}")
        parts: list[str] = []
        tool_calls: list[dict] = []
        tokens = 0
        try:
            for raw in upstream:
                if run["_stop"].is_set():
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except Exception:
                    continue
                msg = event.get("message") or {}
                piece = msg.get("content") or ""
                if piece:
                    parts.append(piece)
                    run["current_text"] = "".join(parts)
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    if isinstance(args, dict):
                        tool_calls.append({"name": fn.get("name", ""),
                                           "arguments": args})
                if event.get("done"):
                    tokens = int((event.get("prompt_eval_count") or 0)
                                 + (event.get("eval_count") or 0))
                    break
        finally:
            try:
                upstream.close()
            except Exception:
                pass
        text = "".join(parts)
        if not tool_calls:
            # A small model may answer with a fenced JSON tool call
            # instead of a native one — understand that too.
            parsed = _parse_fenced_tool_call(text)
            if parsed:
                tool_calls = parsed
                text = _strip_fenced_json(text)
        return text, tool_calls, tokens

    def _airllm_call(self, run: dict, model: str) -> tuple[str, list[dict], int]:
        from airllm_provider import AirLLMError

        provider = self.sidecar.airllm_provider()
        if not provider.is_installed()["installed"]:
            raise RunError("AirLLM is not installed yet — install it in Settings → Models → AirLLM.")
        if provider.status()["loaded"] != model:
            raise RunError(f"{model} is not loaded yet — load it in Settings → Models → AirLLM first.")
        transcript = list(run["transcript"])
        system = tools_mod.airllm_tool_prompt(
            tools_mod.enabled_tool_names(self.sidecar))
        if transcript and transcript[0].get("role") == "system":
            transcript[0] = {"role": "system",
                             "content": transcript[0]["content"] + "\n\n" + system}
        else:
            transcript.insert(0, {"role": "system", "content": system})
        try:
            reply, tokens = provider.chat(transcript, max_new_tokens=512)
        except AirLLMError as e:
            raise RunError(str(e))
        run["current_text"] = reply
        parsed = _parse_fenced_tool_call(reply)
        if parsed:
            return _strip_fenced_json(reply), parsed, tokens
        return reply, [], tokens

    # -- one tool call -------------------------------------------------
    def _run_one_tool(self, run: dict, call: dict) -> None:
        sidecar = self.sidecar
        tool = str(call.get("name") or "").strip()
        args = call.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        session = sidecar.get_session(run["session_id"]) or {}
        run["step_count"] += 1
        step = {
            "n": run["step_count"],
            "tool": tool,
            "args": {k: (str(v)[:300] if not isinstance(v, (dict, list)) else v)
                     for k, v in args.items()},
            "summary": _tool_summary(tool, args),
            "outcome": "ok",
            "result": "",
            "artifact_id": None,
            "duration_ms": 0,
        }
        run["steps"].append(step)
        started = time.time()

        def _record(outcome: str, result: str, artifact_id=None):
            step["outcome"] = outcome
            step["result"] = result[:2000]
            step["artifact_id"] = artifact_id
            step["duration_ms"] = int((time.time() - started) * 1000)
            # Persist the step so the chat shows it after a reload.
            try:
                sidecar.add_message(run["session_id"], "tool", json.dumps(step))
            except Exception:
                pass
            # And feed the result back to the model.
            if run["model"].startswith("airllm:"):
                run["transcript"].append(
                    {"role": "user",
                     "content": f"Tool {tool} ({outcome}): {result[:2000]}"})
            else:
                run["transcript"].append(
                    {"role": "tool",
                     "content": f"Tool {tool} ({outcome}): {result[:2000]}"})

        definition = tools_mod.TOOL_BY_NAME.get(tool)
        if not definition:
            run["tool_errors"] += 1
            _record("error", f"No tool named '{tool}'. Available tools: "
                    + ", ".join(sorted(tools_mod.TOOL_BY_NAME)))
            return
        # A switched-off group refuses here, on the existing denial
        # path (logged as denied, no approval asked, no tool error
        # counted — the same as a user denial).
        group = tools_mod.group_of_tool(tool)
        if group is not None and tool not in tools_mod.enabled_tool_names(sidecar):
            reason = (f"The '{group}' tool group is switched off "
                      "in Library → Tools.")
            tools_mod.log_tool(sidecar, run["session_id"], run["run_id"],
                               tool, _approval_scope(tool, args), False,
                               reason, 0)
            _record("denied", reason)
            return
        # Pre-check: the denylist and the workspace guard run BEFORE
        # any approval is asked — a refused tool never asks the user.
        try:
            _precheck_tool(sidecar, session, tool, args)
        except ToolError as e:
            run["tool_errors"] += 1
            tools_mod.log_tool(sidecar, run["session_id"], run["run_id"],
                               tool, _approval_scope(tool, args), False,
                               str(e), 0)
            _record("refused" if "blocked" in str(e) or "outside the workspace" in str(e)
                    else "error", str(e))
            return
        # Permission: read-only tools never need approval. Mutating
        # tools do, unless the mode allows them or the user already
        # said "always" for this tool + target in this session.
        # Emergency stop: no tool runs while it is on.
        if tools_mod.emergency_stopped(sidecar)["stopped"]:
            tools_mod.log_tool(sidecar, run["session_id"], run["run_id"],
                               tool, _approval_scope(tool, args), False,
                               "Emergency stop is on.", 0)
            _record("denied", "Emergency stop is on — tool blocked. "
                              "Resume from Backup & Safety to continue.")
            run["_stop"].set()
            return
        needs_approval = False
        if tool in tools_mod.HIGH_RISK_TOOLS:
            # High-risk tools always ask, in every permission mode.
            needs_approval = True
        elif definition["mutating"]:
            mode = run["permission_mode"]
            if mode == "full":
                needs_approval = False
            elif mode == "edit" and definition["kind"] == "file":
                needs_approval = False
            else:
                needs_approval = True
        scope = _approval_scope(tool, args)
        if (needs_approval and tool not in tools_mod.HIGH_RISK_TOOLS and
                tools_mod.is_always_allowed(sidecar, run["session_id"], tool, scope)):
            needs_approval = False
        if needs_approval:
            run["status"] = "waiting_approval"
            run["pending_approval"] = {
                "tool": tool, "args": step["args"],
                "summary": step["summary"], "scope": scope,
                "risk": tools_mod.tool_risk(tool),
            }
            run["_approval"].clear()
            run["_approval_decision"] = None
            answered = run["_approval"].wait(timeout=APPROVAL_TIMEOUT)
            pending = run["pending_approval"]
            run["pending_approval"] = None
            if run["_stop"].is_set():
                _record("denied", "The run was stopped while waiting for approval.")
                self._finish_stopped(run)
                return
            if not answered:
                run["status"] = "error"
                run["error"] = ("Nobody answered the approval in 10 minutes — "
                                "the run was cancelled.")
                _record("denied", "Nobody answered the approval in time.")
                return
            decision = run["_approval_decision"]
            run["status"] = "running"
            if decision == "deny":
                tools_mod.log_tool(sidecar, run["session_id"], run["run_id"],
                                   tool, scope, False, "The user denied this action.", 0)
                _record("denied", "The user denied this action.")
                return
            if decision == "always":
                tools_mod.allow_always(sidecar, run["session_id"], tool, scope)
        try:
            result = tools_mod.execute_tool(sidecar, session, tool, args,
                                            run["session_id"], run["run_id"])
        except ToolError as e:
            # Refused by the denylist / workspace guard, or failed.
            # The model gets the reason and can correct itself; three
            # bad calls in a row end the run (see _run_loop).
            run["tool_errors"] += 1
            _record("refused" if "blocked" in str(e) or "outside the workspace" in str(e)
                    else "error", str(e))
            return
        run["tool_errors"] = 0
        artifact_id = result.get("artifact_id") if isinstance(result, dict) else None
        _record("ok", format_tool_result(tool, result), artifact_id=artifact_id)


def _precheck_tool(sidecar, session: dict | None, tool: str, args: dict) -> None:
    """The checks that run before any approval is asked: the shell
    denylist + path scan, and the workspace guard for file paths.
    Raises ToolError with the plain reason when the call is refused.
    Execution itself re-checks (defence in depth), so a pre-check pass
    is never the only guard."""
    if tool == "run_shell":
        command = str(args.get("command") or "").strip()
        if not command:
            raise ToolError("Run what? Give a command.")
        tools_mod.check_shell_denylist(command)
        tools_mod.check_shell_paths(sidecar, session, command)
        return
    if tool in ("read_file", "write_file", "delete_file"):
        tools_mod.resolve_inside(sidecar, session, str(args.get("path") or ""))
        return
    if tool in ("list_dir", "search_files"):
        raw = str(args.get("path") or "").strip()
        if raw:
            tools_mod.resolve_inside(sidecar, session, raw)
        return
    if tool == "create_artifact":
        if str(args.get("kind") or "").strip() not in tools_mod.ARTIFACT_KINDS:
            raise ToolError(f"Unknown artifact kind '{args.get('kind')}' — use code, document, table or chart.")
        if args.get("content") is None or str(args.get("content")).strip() == "":
            raise ToolError("An artifact needs content.")
        return


def _tool_summary(tool: str, args: dict) -> str:
    """One plain line for the step card, e.g. 'Read file notes.txt'."""
    path = str(args.get("path") or "")[:120]
    if tool == "read_file":
        return f"Read file {path or '(no path)'}"
    if tool == "write_file":
        return f"Write file {path or '(no path)'}"
    if tool == "delete_file":
        return f"Delete file {path or '(no path)'}"
    if tool == "list_dir":
        return f"List folder {path or 'workspace'}"
    if tool == "search_files":
        return f"Search for “{str(args.get('query') or '')[:80]}”"
    if tool == "run_shell":
        return f"Run: {str(args.get('command') or '')[:120]}"
    if tool == "create_artifact":
        return f"Create {args.get('kind', 'artifact')}: {str(args.get('title') or '')[:80]}"
    return f"{tool}"


def _approval_scope(tool: str, args: dict) -> str:
    """What an 'Allow always for this session' covers: the tool plus
    its target, so 'always' for one file does not allow every file."""
    return str(args.get("path") or args.get("command") or args.get("title") or "")[:200]


def _parse_fenced_tool_call(text: str) -> list[dict] | None:
    """A model that answers with a fenced JSON tool call instead of a
    native one: ```json {"tool": "read_file", "arguments": {...}} ```"""
    candidates: list[str] = []
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        candidates.append(m.group(1))
    stripped = text.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append(stripped)
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if "tool" in obj and isinstance(obj.get("arguments"), dict):
            return [{"name": str(obj["tool"]), "arguments": obj["arguments"]}]
        if isinstance(obj.get("tool_calls"), list):
            out = []
            for tc in obj["tool_calls"]:
                if isinstance(tc, dict) and "tool" in tc:
                    out.append({"name": str(tc["tool"]),
                                "arguments": tc.get("arguments") or {}})
            if out:
                return out
    return None


def _strip_fenced_json(text: str) -> str:
    return re.sub(r"```(?:json)?\s*\{.*?\}\s*```", "", text, flags=re.S).strip()
