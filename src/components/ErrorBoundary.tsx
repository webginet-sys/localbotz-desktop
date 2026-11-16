import { Component, type ReactNode } from "react";

/** Catches a render crash in one page and shows a plain message
 * instead of a blank app. */
export default class ErrorBoundary extends Component<
  { children: ReactNode },
  { error: Error | null }
> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  render() {
    if (this.state.error) {
      return (
        <div className="mx-auto max-w-2xl px-6 py-12">
          <h1 className="page-title">Something went wrong on this page</h1>
          <p className="page-sub">
            The rest of the app is fine. This is a bug — please report what
            you clicked.
          </p>
          <pre className="card mt-4 overflow-auto text-xs">
            {String(this.state.error.message)}
          </pre>
          <button
            className="btn-primary mt-4"
            onClick={() => this.setState({ error: null })}
          >
            Try again
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
