import type { Tab } from "../lib/nav";
import NotificationBell from "./NotificationBell";
import ReminderBell from "./ReminderBell";

export default function TitleTabs({
  tabs,
  activeId,
  onSelect,
  onClose,
  onNew,
  readOnly = false,
  onOpenReminders,
}: {
  tabs: Tab[];
  activeId: string;
  onSelect: (id: string) => void;
  onClose: (id: string) => void;
  onNew: () => void;
  readOnly?: boolean;
  onOpenReminders?: () => void;
}) {
  return (
    <div className="flex items-end gap-1 border-b border-gray-200 bg-[#f7fafa] px-2 pt-1 dark:border-slate-700 dark:bg-slate-900">
      {tabs.map((tab) => (
        <button
          key={tab.id}
          className={`tab ${tab.id === activeId ? "active" : ""}`}
          onClick={() => onSelect(tab.id)}
        >
          {tab.title}
          {tabs.length > 1 && (
            <span
              className="close"
              onClick={(e) => {
                e.stopPropagation();
                onClose(tab.id);
              }}
              title="Close tab"
            >
              ×
            </span>
          )}
        </button>
      ))}
      <button
        className="mb-1 ml-1 rounded-md px-2 py-1 text-gray-500 hover:bg-gray-200 dark:hover:bg-slate-700"
        onClick={onNew}
        title="New session"
      >
        +
      </button>
      <div className="mb-1 ml-auto flex items-center gap-1">
        <ReminderBell readOnly={readOnly} onOpenReminders={onOpenReminders} />
        <NotificationBell />
      </div>
    </div>
  );
}
