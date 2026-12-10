import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Check,
  ExternalLink,
  Save,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { StatusBadge } from "./StatusBadge";

const PLATFORM_META = {
  linkedin: {
    name: "LinkedIn",
    accent: "border-sky-500/30",
    avatarBg: "bg-sky-600",
    avatarText: "in",
    handle: "PostPilot AI • Personal / Profile",
  },
  instagram: {
    name: "Instagram",
    accent: "border-rose-500/30",
    avatarBg: "bg-gradient-to-tr from-amber-500 via-rose-500 to-purple-600",
    avatarText: "IG",
    handle: "@postpilot.ai",
  },
  facebook: {
    name: "Facebook",
    accent: "border-blue-500/30",
    avatarBg: "bg-blue-600",
    avatarText: "f",
    handle: "PostPilot AI Page",
  },
};

function formatKB(bytes) {
  if (!bytes) return "";
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function PlatformPreviewCard({
  postId,
  variant,
  mediaVariant,
  thumbnailUrl,
  fallbackImageUrl,
  apiConfigured,
  linkedInStatus,
  onReconnectLinkedIn,
  onSaveEdit,
  onToggleApprove,
}) {
  const meta = PLATFORM_META[variant.platform] || PLATFORM_META.linkedin;
  const [caption, setCaption] = useState(variant.caption);
  const [hashtagsText, setHashtagsText] = useState((variant.hashtags || []).join(" "));
  const [saving, setSaving] = useState(false);
  const [toggling, setToggling] = useState(false);

  useEffect(() => {
    setCaption(variant.caption);
    setHashtagsText((variant.hashtags || []).join(" "));
  }, [variant.caption, variant.hashtags, variant.updated_at]);

  const parsedTags = hashtagsText
    .split(/[\s,]+/)
    .map((t) => t.trim())
    .filter(Boolean)
    .map((t) => (t.startsWith("#") ? t : `#${t}`));

  const isDirty =
    caption.trim() !== variant.caption.trim() ||
    parsedTags.join(" ") !== (variant.hashtags || []).join(" ");

  const isPublished = variant.status === "published";
  const isPublishing = variant.status === "publishing";

  const handleSave = async () => {
    if (!caption.trim()) return;
    setSaving(true);
    try {
      await onSaveEdit(postId, variant.platform, {
        caption: caption.trim(),
        hashtags: parsedTags,
      });
    } finally {
      setSaving(false);
    }
  };

  const handleApproveToggle = async () => {
    if (isDirty) {
      await handleSave();
    }
    setToggling(true);
    try {
      await onToggleApprove(postId, variant.platform, !variant.approved);
    } finally {
      setToggling(false);
    }
  };

  const previewUrl = mediaVariant?.preview_url || fallbackImageUrl;
  const isVideo = mediaVariant?.media_type === "video";
  const isLinkedIn = variant.platform === "linkedin";
  const displayHandle =
    isLinkedIn && linkedInStatus?.display_name
      ? linkedInStatus.display_name
      : meta.handle;
  const linkedInReconnectRequired = Boolean(
    isLinkedIn && linkedInStatus?.reconnect_required
  );

  return (
    <article
      className={`preview-card rounded-2xl border bg-slate-900/80 p-4 shadow-lg shadow-black/20 sm:p-5 ${meta.accent}`}
    >
      {/* Header */}
      <header className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 pb-3">
        <div className="flex items-center gap-2.5">
          <div
            className={`flex h-9 w-9 items-center justify-center rounded-xl text-xs font-bold text-white ${meta.avatarBg}`}
            aria-hidden="true"
          >
            {meta.avatarText}
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-semibold text-white">{meta.name}</h3>
              {variant.tone && (
                <span className="rounded-md bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-indigo-300">
                  {variant.tone}
                </span>
              )}
            </div>
            <p className="text-xs text-slate-400">{displayHandle}</p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
              apiConfigured
                ? "bg-emerald-500/10 text-emerald-300"
                : linkedInReconnectRequired
                ? "bg-amber-500/15 text-amber-300"
                : "bg-slate-800 text-slate-400"
            }`}
          >
            {apiConfigured
              ? "API Ready"
              : linkedInReconnectRequired
              ? "Reconnect Needed"
              : "No API Token"}
          </span>
          <StatusBadge status={variant.status} approved={variant.approved} />
        </div>
      </header>

      {linkedInReconnectRequired && (
        <div
          role="status"
          className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
            <span>
              {linkedInStatus?.decrypt_error
                ? "LinkedIn credentials could not be decrypted. Reconnect LinkedIn before publishing."
                : linkedInStatus?.expired
                ? "LinkedIn session expired. Reconnect LinkedIn before publishing."
                : "LinkedIn is missing publishing permission (w_member_social). Reconnect to publish."}
            </span>
          </div>
          {linkedInStatus?.oauth_configured && typeof onReconnectLinkedIn === "function" && (
            <button
              type="button"
              onClick={onReconnectLinkedIn}
              className="rounded-lg border border-amber-400/40 bg-amber-500/20 px-2.5 py-1 text-[11px] font-semibold text-amber-100 hover:bg-amber-500/30"
            >
              Reconnect LinkedIn
            </button>
          )}
        </div>
      )}

      {/* Platform-Optimized Media Preview */}
      {previewUrl && (
        <div className="mb-3 overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
          {isVideo ? (
            <video
              src={previewUrl}
              poster={thumbnailUrl || undefined}
              controls
              playsInline
              preload="metadata"
              className="max-h-72 w-full bg-black"
            />
          ) : (
            <img
              src={previewUrl}
              alt={`${meta.name} optimized preview`}
              className="max-h-80 w-full bg-slate-950 object-contain"
            />
          )}

          {mediaVariant && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/80 bg-slate-900/70 px-3 py-1.5 text-[11px] text-slate-400">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-indigo-300">
                  {mediaVariant.aspect_ratio_label}
                </span>
                {mediaVariant.width && mediaVariant.height && (
                  <span>
                    {mediaVariant.width}×{mediaVariant.height}
                  </span>
                )}
                <span>{mediaVariant.mime_type}</span>
                {mediaVariant.file_size_bytes && <span>{formatKB(mediaVariant.file_size_bytes)}</span>}
              </div>
              <span className="capitalize text-slate-300">
                {mediaVariant.processing_status.replaceAll("_", " ")}
              </span>
            </div>
          )}
        </div>
      )}

      {/* Platform-Specific Validation Warnings */}
      {mediaVariant?.validation_warnings?.length > 0 && (
        <div className="mb-3 space-y-1">
          {mediaVariant.validation_warnings.map((warn, idx) => (
            <div
              key={idx}
              className="flex items-start gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-200"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-400" aria-hidden="true" />
              <span>{warn}</span>
            </div>
          ))}
        </div>
      )}

      {/* Editable Caption */}
      <div className="space-y-3">
        <div>
          <label
            htmlFor={`caption-${postId}-${variant.platform}`}
            className="mb-1 block text-xs font-medium text-slate-300"
          >
            Editable Caption
          </label>
          <textarea
            id={`caption-${postId}-${variant.platform}`}
            rows={5}
            disabled={isPublished || isPublishing}
            value={caption}
            onChange={(e) => setCaption(e.target.value)}
            className="w-full rounded-xl border border-slate-700/80 bg-slate-950/75 px-3 py-2.5 text-sm leading-relaxed text-slate-100 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 disabled:opacity-60"
          />
        </div>

        <div>
          <label
            htmlFor={`tags-${postId}-${variant.platform}`}
            className="mb-1 block text-xs font-medium text-slate-300"
          >
            Hashtags (space-separated)
          </label>
          <input
            id={`tags-${postId}-${variant.platform}`}
            type="text"
            disabled={isPublished || isPublishing}
            value={hashtagsText}
            onChange={(e) => setHashtagsText(e.target.value)}
            className="min-h-11 w-full rounded-xl border border-slate-700/80 bg-slate-950/75 px-3 py-2 text-xs text-indigo-300 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 disabled:opacity-60"
          />
        </div>
      </div>

      {/* Live API Feedback */}
      {variant.external_post_url && (
        <div className="mt-3 flex items-center justify-between rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
          <span>Published cleanly to {meta.name}.</span>
          <a
            href={variant.external_post_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 font-semibold underline"
          >
            View Post <ExternalLink className="h-3 w-3" aria-hidden="true" />
          </a>
        </div>
      )}

      {variant.status === "failed" && variant.error_message && (
        <div
          role="alert"
          className="mt-3 flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 px-3 py-2.5 text-xs text-rose-200"
        >
          <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
          <div>
            <p className="font-semibold">Publishing failed (no fake success recorded)</p>
            <p className="mt-0.5 text-rose-200/90">{variant.error_message}</p>
          </div>
        </div>
      )}

      {/* Card Footer Actions */}
      {!isPublished && (
        <footer className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-3">
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            {isDirty ? (
              <>
                <ShieldAlert className="h-3.5 w-3.5 text-amber-400" aria-hidden="true" />
                <span className="text-amber-300">Unsaved edits (approval will reset)</span>
              </>
            ) : variant.approved ? (
              <>
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                <span className="text-emerald-300">Approved for publishing</span>
              </>
            ) : (
              <span>Review & approve before publishing</span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {isDirty && (
              <button
                type="button"
                disabled={saving || !caption.trim()}
                onClick={handleSave}
                className="inline-flex min-h-10 items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 hover:bg-slate-700 disabled:opacity-50"
              >
                <Save className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{saving ? "Saving..." : "Save Edits"}</span>
              </button>
            )}

            <button
              type="button"
              disabled={toggling || isPublishing || !caption.trim()}
              onClick={handleApproveToggle}
              className={`inline-flex min-h-10 items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-semibold transition disabled:opacity-50 ${
                variant.approved && !isDirty
                  ? "border border-emerald-500/40 bg-emerald-500/15 text-emerald-200 hover:bg-emerald-500/25"
                  : "bg-emerald-600 text-white hover:bg-emerald-500"
              }`}
            >
              <Check className="h-3.5 w-3.5" aria-hidden="true" />
              <span>
                {toggling
                  ? "Updating..."
                  : variant.approved && !isDirty
                  ? "Approved (Click to Revoke)"
                  : "Approve Caption"}
              </span>
            </button>
          </div>
        </footer>
      )}
    </article>
  );
}
