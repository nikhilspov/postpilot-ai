import { CalendarClock, ChevronRight, History } from "lucide-react";
import { StatusBadge } from "./StatusBadge";

export function HistoryPanel({ posts, activePostId, onSelectPost }) {
  if (!posts.length) {
    return (
      <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-8 text-center">
        <History className="mx-auto mb-3 h-8 w-8 text-slate-500" aria-hidden="true" />
        <h2 className="text-base font-semibold text-white">No campaigns yet</h2>
        <p className="mt-1 text-sm text-slate-400">
          Create your first post in the Workspace tab to see drafts, approvals, and publish logs here.
        </p>
      </section>
    );
  }

  return (
    <section aria-labelledby="history-heading" className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 id="history-heading" className="text-lg font-semibold text-white">
            Campaign History & Publish Queue
          </h2>
          <p className="text-sm text-slate-400">
            Select any campaign to inspect platform statuses, audit logs, or publish remaining variants.
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {posts.map((post) => {
          const isActive = post.id === activePostId;
          const approvedCount = post.platforms.filter((p) => p.approved).length;
          return (
            <button
              key={post.id}
              type="button"
              onClick={() => onSelectPost(post)}
              className={`flex w-full flex-col justify-between rounded-2xl border p-4 text-left transition ${
                isActive
                  ? "border-indigo-500 bg-indigo-500/10"
                  : "border-slate-800 bg-slate-900/70 hover:border-slate-700 hover:bg-slate-900"
              }`}
            >
              <div>
                <div className="mb-2 flex items-start justify-between gap-2">
                  <h3 className="line-clamp-1 text-sm font-semibold text-white">{post.topic}</h3>
                  <StatusBadge status={post.status} />
                </div>
                <p className="line-clamp-2 text-xs text-slate-400">{post.source_text}</p>
              </div>

              <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 pt-3 text-xs text-slate-400">
                <div className="flex flex-wrap items-center gap-1.5">
                  {post.platforms.map((p) => (
                    <span
                      key={p.id}
                      className="rounded-md border border-slate-700 bg-slate-950/70 px-2 py-0.5 capitalize text-slate-300"
                    >
                      {p.platform}: {p.status.replace("_", " ")}
                    </span>
                  ))}
                </div>
                <span className="inline-flex items-center gap-1 text-indigo-300">
                  {approvedCount}/{post.platforms.length} approved
                  <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
              </div>

              {post.scheduled_at && (
                <div className="mt-2 flex items-center gap-1.5 text-[11px] text-sky-300">
                  <CalendarClock className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Scheduled for: {new Date(post.scheduled_at).toLocaleString()}</span>
                </div>
              )}
            </button>
          );
        })}
      </div>
    </section>
  );
}
