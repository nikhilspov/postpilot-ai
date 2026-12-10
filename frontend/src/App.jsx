import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  CalendarClock,
  CheckCircle2,
  Crop,
  Film,
  History,
  LayoutGrid,
  Link2,
  RefreshCw,
  Rocket,
  Send,
  ShieldCheck,
  Sparkles,
  X,
  XCircle,
} from "lucide-react";
import {
  disconnectLinkedIn,
  fetchHealth,
  fetchLinkedInAuthStatus,
  generatePost,
  listPosts,
  publishApproved,
  reprocessPostMedia,
  savePlatformDraft,
  schedulePost,
  setPlatformApproval,
  startLinkedInLogin,
} from "./api";
import { ComposerForm } from "./components/ComposerForm";
import { HistoryPanel } from "./components/HistoryPanel";
import { PlatformConnections } from "./components/PlatformConnections";
import { PlatformPreviewCard } from "./components/PlatformPreviewCard";
import { StatusBadge } from "./components/StatusBadge";

const LINKEDIN_CALLBACK_MESSAGES = {
  invalid_state:
    "LinkedIn sign-in session could not be verified. Please try connecting again.",
  state_expired:
    "Your LinkedIn sign-in session expired (10-minute limit). Please try connecting again.",
  access_denied: "LinkedIn authorization was cancelled or denied.",
  missing_code:
    "LinkedIn did not return an authorization code. Please try connecting again.",
  missing_publish_scope:
    "LinkedIn signed in, but the required publishing permission (w_member_social) was not granted. Reconnect and approve posting permission.",
  oauth_not_configured:
    "LinkedIn OAuth is not configured on the backend server. Check backend/.env settings.",
  provider_error:
    "LinkedIn returned an authentication error. Please try connecting again.",
  oauth_error: "LinkedIn connection could not be completed. Please try again.",
};

const GENERIC_LINKEDIN_ERROR_MESSAGE =
  "Unable to complete LinkedIn connection. Please try again.";

export default function App() {
  const [activeTab, setActiveTab] = useState("workspace");
  const [health, setHealth] = useState(null);
  const [healthError, setHealthError] = useState("");
  const [linkedInStatus, setLinkedInStatus] = useState(null);
  const [isLoadingConnections, setIsLoadingConnections] = useState(false);
  const [isDisconnectingLinkedIn, setIsDisconnectingLinkedIn] = useState(false);
  const [connectionError, setConnectionError] = useState("");
  const [posts, setPosts] = useState([]);
  const [activePost, setActivePost] = useState(null);
  const [isGenerating, setIsGenerating] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [isPublishing, setIsPublishing] = useState(false);
  const [isReprocessing, setIsReprocessing] = useState(false);
  const [scheduleTime, setScheduleTime] = useState("");
  const [banner, setBanner] = useState(null);

  // Post-generation re-crop controls synced with activePost.media
  const [reAspect, setReAspect] = useState("auto");
  const [reCropMode, setReCropMode] = useState("auto");

  useEffect(() => {
    if (activePost?.media) {
      setReAspect(activePost.media.aspect_preset || "auto");
      setReCropMode(activePost.media.crop_mode || "auto");
    }
  }, [activePost?.id, activePost?.media?.aspect_preset, activePost?.media?.crop_mode]);

  const refreshAll = useCallback(async () => {
    setIsLoadingConnections(true);
    try {
      const [healthRes, postsRes, liRes] = await Promise.allSettled([
        fetchHealth(),
        listPosts(),
        fetchLinkedInAuthStatus(),
      ]);

      if (healthRes.status === "fulfilled") {
        setHealth(healthRes.value);
        setHealthError("");
      } else {
        setHealthError(healthRes.reason?.message || "Backend is unreachable.");
      }

      if (postsRes.status === "fulfilled") {
        const p = postsRes.value;
        setPosts(p);
        setActivePost((prev) => {
          if (!prev) return p[0] || null;
          return p.find((item) => item.id === prev.id) || p[0] || null;
        });
      }

      if (liRes.status === "fulfilled") {
        setLinkedInStatus(liRes.value);
        setConnectionError("");
      } else {
        setConnectionError(
          liRes.reason?.message || "Unable to fetch LinkedIn connection status."
        );
      }
    } finally {
      setIsLoadingConnections(false);
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const linkedInCallback = params.get("linkedin");
    const reasonCode = params.get("reason");

    if (linkedInCallback) {
      if (linkedInCallback === "connected") {
        setBanner({
          type: "success",
          text: "LinkedIn account connected successfully. Encrypted credentials are saved for publishing.",
        });
      } else if (linkedInCallback === "error") {
        const safeText =
          (reasonCode && LINKEDIN_CALLBACK_MESSAGES[reasonCode]) ||
          GENERIC_LINKEDIN_ERROR_MESSAGE;
        setBanner({ type: "error", text: safeText });
      }

      params.delete("linkedin");
      params.delete("reason");
      const remainingQuery = params.toString();
      const cleanUrl = `${window.location.pathname}${
        remainingQuery ? `?${remainingQuery}` : ""
      }${window.location.hash || ""}`;
      window.history.replaceState({}, document.title, cleanUrl);
    }

    refreshAll();
  }, [refreshAll]);

  const handleDisconnectLinkedIn = async () => {
    setIsDisconnectingLinkedIn(true);
    setConnectionError("");
    setBanner(null);
    try {
      const res = await disconnectLinkedIn();
      if (res?.status) {
        setLinkedInStatus(res.status);
      }
      await refreshAll();
      setBanner({
        type: "info",
        text: res?.removed
          ? "LinkedIn OAuth account disconnected. Existing posts, drafts, media, and logs remain preserved."
          : "No stored LinkedIn OAuth session was active.",
      });
    } catch (err) {
      const msg = err.message || "Failed to disconnect LinkedIn account.";
      setConnectionError(msg);
      setBanner({ type: "error", text: msg });
    } finally {
      setIsDisconnectingLinkedIn(false);
    }
  };

  const mergeUpdatedPost = (updated) => {
    setActivePost(updated);
    setPosts((prev) => {
      const exists = prev.some((p) => p.id === updated.id);
      if (!exists) return [updated, ...prev];
      return prev.map((p) => (p.id === updated.id ? updated : p));
    });
  };

  const handleGenerate = async (payload) => {
    setIsGenerating(true);
    setUploadProgress(0);
    setBanner(null);
    try {
      const created = await generatePost(payload, (pct) => setUploadProgress(pct));
      mergeUpdatedPost(created);
      setBanner({
        type: "success",
        text: "Media optimized and Gemini captions generated. Review and approve each platform card before publishing.",
      });
    } catch (err) {
      setBanner({ type: "error", text: err.message });
    } finally {
      setIsGenerating(false);
      setUploadProgress(0);
    }
  };

  const handleReprocessMedia = async () => {
    if (!activePost) return;
    setIsReprocessing(true);
    setBanner(null);
    try {
      const updated = await reprocessPostMedia(activePost.id, {
        aspectPreset: reAspect,
        cropMode: reCropMode,
        cropFocusX: activePost.media?.crop_focus_x ?? 0.5,
        cropFocusY: activePost.media?.crop_focus_y ?? 0.5,
      });
      mergeUpdatedPost(updated);
      setBanner({
        type: "info",
        text: "Regenerated platform-specific image previews. Please re-approve updated cards before publishing.",
      });
    } catch (err) {
      setBanner({ type: "error", text: err.message });
    } finally {
      setIsReprocessing(false);
    }
  };

  const handleSaveEdit = async (postId, platform, data) => {
    setBanner(null);
    try {
      const updated = await savePlatformDraft(postId, platform, data);
      mergeUpdatedPost(updated);
      setBanner({
        type: "info",
        text: `Saved edits for ${platform}. Please approve the updated caption before publishing.`,
      });
    } catch (err) {
      setBanner({ type: "error", text: err.message });
    }
  };

  const handleToggleApprove = async (postId, platform, approved) => {
    setBanner(null);
    try {
      const updated = await setPlatformApproval(postId, platform, approved);
      mergeUpdatedPost(updated);
    } catch (err) {
      setBanner({ type: "error", text: err.message });
    }
  };

  const handlePublishApproved = async () => {
    if (!activePost) return;
    const approvedPlatforms = activePost.platforms
      .filter((p) => p.approved && p.status !== "published")
      .map((p) => p.platform);

    if (approvedPlatforms.length === 0) {
      setBanner({
        type: "error",
        text: "Approve at least one platform caption first. Publishing is blocked without explicit approval.",
      });
      return;
    }

    setIsPublishing(true);
    setBanner(null);
    try {
      const updated = await publishApproved(activePost.id, approvedPlatforms);
      mergeUpdatedPost(updated);

      const failed = updated.platforms.filter((p) => p.status === "failed");
      const published = updated.platforms.filter((p) => p.status === "published");
      if (failed.length && !published.length) {
        setBanner({
          type: "error",
          text: `Publishing failed for ${failed.map((f) => f.platform).join(", ")}. See card details below.`,
        });
      } else if (failed.length) {
        setBanner({
          type: "info",
          text: `Published ${published.length} platform(s); ${failed.length} failed.`,
        });
      } else {
        setBanner({
          type: "success",
          text: `Successfully published to ${published.map((p) => p.platform).join(", ")}!`,
        });
      }
    } catch (err) {
      setBanner({ type: "error", text: err.message });
    } finally {
      setIsPublishing(false);
    }
  };

  const handleSchedule = async () => {
    if (!activePost || !scheduleTime) {
      setBanner({ type: "error", text: "Pick a future date and time to schedule." });
      return;
    }
    const approvedPlatforms = activePost.platforms
      .filter((p) => p.approved && p.status !== "published")
      .map((p) => p.platform);

    if (approvedPlatforms.length === 0) {
      setBanner({
        type: "error",
        text: "Approve at least one platform caption before scheduling.",
      });
      return;
    }

    try {
      const isoUtc = new Date(scheduleTime).toISOString();
      const updated = await schedulePost(activePost.id, {
        scheduledAt: isoUtc,
        platforms: approvedPlatforms,
      });
      mergeUpdatedPost(updated);
      setBanner({
        type: "success",
        text: `Campaign scheduled for ${new Date(isoUtc).toLocaleString()}.`,
      });
    } catch (err) {
      setBanner({ type: "error", text: err.message });
    }
  };

  const approvedReadyCount = activePost
    ? activePost.platforms.filter((p) => p.approved && p.status !== "published").length
    : 0;

  return (
    <div className="min-h-screen bg-gradient-to-b from-slate-950 via-slate-950 to-slate-900 text-slate-100">
      {/* Top Navbar */}
      <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-slate-950/85 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-gradient-to-br from-indigo-500 to-violet-600 shadow-lg shadow-indigo-500/25">
              <Rocket className="h-5 w-5 text-white" aria-hidden="true" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-base font-bold tracking-tight text-white sm:text-lg">
                  PostPilot AI
                </h1>
                <span className="rounded-full border border-indigo-500/30 bg-indigo-500/15 px-2 py-0.5 text-[11px] font-medium text-indigo-300">
                  Media Studio
                </span>
              </div>
              <p className="text-xs text-slate-400">
                Dynamic Media Optimization, Video & Human-Approved Social Publishing
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${
                health && !healthError
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-rose-500/30 bg-rose-500/10 text-rose-300"
              }`}
            >
              <Activity className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{health && !healthError ? "Backend Online" : "Backend Offline"}</span>
            </span>

            {health && (
              <>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${
                    health.ai?.gemini_configured
                      ? "border-indigo-500/30 bg-indigo-500/10 text-indigo-300"
                      : "border-amber-500/30 bg-amber-500/10 text-amber-300"
                  }`}
                >
                  <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{health.ai?.gemini_configured ? "Gemini Ready" : "Gemini Key Missing"}</span>
                </span>

                <span
                  className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${
                    health.media?.ffmpeg_available
                      ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                      : "border-slate-700 bg-slate-900 text-slate-400"
                  }`}
                >
                  <Film className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{health.media?.ffmpeg_available ? "FFmpeg Ready" : "FFmpeg Missing"}</span>
                </span>

                <a
                  href="#connected-accounts"
                  onClick={() => setActiveTab("workspace")}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium transition hover:opacity-90 ${
                    linkedInStatus?.publishing_ready || health.platforms?.linkedin?.publishing_ready
                      ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                      : linkedInStatus?.reconnect_required || health.platforms?.linkedin?.reconnect_required
                      ? "border-amber-500/30 bg-amber-500/10 text-amber-300"
                      : "border-slate-700 bg-slate-900 text-slate-300"
                  }`}
                >
                  <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>
                    {linkedInStatus?.publishing_ready || health.platforms?.linkedin?.publishing_ready
                      ? linkedInStatus?.source === "oauth"
                        ? "LinkedIn OAuth"
                        : "LinkedIn .env"
                      : linkedInStatus?.reconnect_required ||
                        health.platforms?.linkedin?.reconnect_required
                      ? "LinkedIn Reconnect"
                      : "LinkedIn Off"}
                  </span>
                </a>
              </>
            )}

            <button
              type="button"
              onClick={refreshAll}
              title="Refresh status and posts"
              className="inline-flex min-h-9 items-center gap-1 rounded-xl border border-slate-800 bg-slate-900 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden sm:inline">Refresh</span>
            </button>
          </div>
        </div>

        <nav aria-label="Primary" className="mx-auto flex max-w-7xl gap-1 px-4 pb-2 sm:px-6">
          <button
            type="button"
            onClick={() => setActiveTab("workspace")}
            className={`inline-flex min-h-10 items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
              activeTab === "workspace"
                ? "bg-indigo-600 text-white"
                : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200"
            }`}
          >
            <LayoutGrid className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Compose & Approve</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("history")}
            className={`inline-flex min-h-10 items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
              activeTab === "history"
                ? "bg-indigo-600 text-white"
                : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200"
            }`}
          >
            <History className="h-3.5 w-3.5" aria-hidden="true" />
            <span>History & Queue ({posts.length})</span>
          </button>
        </nav>
      </header>

      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        <div aria-live="polite">
          {healthError && (
            <div
              role="alert"
              className="mb-5 flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-200"
            >
              <XCircle className="h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
              <span>
                Cannot reach FastAPI backend ({healthError}). Make sure uvicorn is running on port 8001.
              </span>
            </div>
          )}

          {banner && (
            <div
              role={banner.type === "error" ? "alert" : "status"}
              className={`mb-5 flex items-center justify-between gap-2 rounded-xl border px-4 py-3 text-sm ${
                banner.type === "error"
                  ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
                  : banner.type === "success"
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                  : "border-indigo-500/40 bg-indigo-500/10 text-indigo-200"
              }`}
            >
              <div className="flex items-center gap-2">
                {banner.type === "error" ? (
                  <XCircle className="h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
                ) : (
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" aria-hidden="true" />
                )}
                <span>{banner.text}</span>
              </div>
              <button
                type="button"
                aria-label="Dismiss notification"
                onClick={() => setBanner(null)}
                className="rounded-lg p-1 text-slate-400 transition hover:bg-slate-800/70 hover:text-white"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
          )}
        </div>

        {activeTab === "history" ? (
          <HistoryPanel
            posts={posts}
            activePostId={activePost?.id}
            onSelectPost={(post) => {
              setActivePost(post);
              setActiveTab("workspace");
            }}
          />
        ) : (
          <>
            <PlatformConnections
              linkedInStatus={linkedInStatus}
              healthPlatforms={health?.platforms}
              isLoading={isLoadingConnections}
              isDisconnecting={isDisconnectingLinkedIn}
              statusError={connectionError}
              onConnectLinkedIn={startLinkedInLogin}
              onDisconnectLinkedIn={handleDisconnectLinkedIn}
              onRefresh={refreshAll}
            />

            <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              {/* Left Column: Composer */}
              <div className="lg:col-span-5">
                <ComposerForm
                  onGenerate={handleGenerate}
                  isGenerating={isGenerating}
                  uploadProgress={uploadProgress}
                  platformReadiness={health?.platforms}
                  linkedInStatus={linkedInStatus}
                  geminiConfigured={Boolean(health?.ai?.gemini_configured)}
                  ffmpegAvailable={Boolean(health?.media?.ffmpeg_available)}
                />
              </div>

            {/* Right Column: Platform Previews & Approval Gate */}
            <div className="space-y-5 lg:col-span-7">
              {!activePost ? (
                <section className="flex min-h-80 flex-col items-center justify-center rounded-2xl border border-dashed border-slate-800 bg-slate-900/40 p-8 text-center">
                  <Sparkles className="mb-3 h-9 w-9 text-indigo-400" aria-hidden="true" />
                  <h2 className="text-lg font-semibold text-white">
                    2. Review Platform Media & Approve Captions
                  </h2>
                  <p className="mt-2 max-w-md text-sm text-slate-400">
                    Choose Text, Image, or Video on the left. PostPilot AI builds platform-specific variants and tailored Gemini captions—waiting for your approval before publishing.
                  </p>
                </section>
              ) : (
                <>
                  {/* Campaign Header & Approval Gate Bar */}
                  <section className="rounded-2xl border border-slate-800 bg-slate-900/75 p-4 sm:p-5">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <p className="text-xs font-medium uppercase tracking-wider text-indigo-400">
                          Active Campaign • {activePost.media_type?.toUpperCase() || "TEXT"}
                        </p>
                        <h2 className="text-lg font-semibold text-white">{activePost.topic}</h2>
                      </div>
                      <StatusBadge status={activePost.status} />
                    </div>

                    {/* Quick Re-Crop Controls for Existing Image Posts */}
                    {activePost.media_type === "image" && (
                      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/80 bg-slate-950/50 p-3 text-xs">
                        <div className="flex items-center gap-1.5 text-slate-300">
                          <Crop className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
                          <span>Adjust image framing:</span>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <select
                            aria-label="Re-crop aspect ratio"
                            value={reAspect}
                            onChange={(e) => setReAspect(e.target.value)}
                            className="min-h-9 rounded-lg border border-slate-700 bg-slate-900 px-2 text-xs text-slate-200"
                          >
                            <option value="auto">Auto</option>
                            <option value="1:1">1:1</option>
                            <option value="4:5">4:5</option>
                            <option value="1.91:1">1.91:1</option>
                            <option value="16:9">16:9</option>
                          </select>
                          <select
                            aria-label="Re-crop mode"
                            value={reCropMode}
                            onChange={(e) => setReCropMode(e.target.value)}
                            className="min-h-9 rounded-lg border border-slate-700 bg-slate-900 px-2 text-xs text-slate-200"
                          >
                            <option value="auto">Auto Subject Crop</option>
                            <option value="fit">Fit Without Crop</option>
                            <option value="manual">Manual Focus</option>
                          </select>
                          <button
                            type="button"
                            disabled={isReprocessing}
                            onClick={handleReprocessMedia}
                            className="min-h-9 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 font-medium text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-50"
                          >
                            {isReprocessing ? "Optimizing..." : "Re-optimize"}
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="mt-4 flex flex-col gap-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 sm:flex-row sm:items-center sm:justify-between">
                      <div className="flex items-center gap-2 text-xs text-slate-300">
                        <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-400" aria-hidden="true" />
                        <span>
                          <strong>{approvedReadyCount}</strong> approved platform(s) ready to publish
                        </span>
                      </div>

                      <button
                        type="button"
                        disabled={isPublishing || approvedReadyCount === 0}
                        onClick={handlePublishApproved}
                        className="inline-flex min-h-11 items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white shadow-lg shadow-emerald-600/20 transition hover:bg-emerald-500 disabled:cursor-not-allowed disabled:bg-slate-800 disabled:text-slate-500"
                      >
                        <Send className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>
                          {isPublishing
                            ? "Publishing..."
                            : `Publish Approved (${approvedReadyCount})`}
                        </span>
                      </button>
                    </div>

                    <div className="mt-3 flex flex-col gap-2 rounded-xl border border-slate-800/70 bg-slate-950/40 p-3 sm:flex-row sm:items-center sm:justify-between">
                      <div className="flex items-center gap-2 text-xs text-slate-400">
                        <CalendarClock className="h-4 w-4 text-sky-400" aria-hidden="true" />
                        <label htmlFor="schedule-datetime">Schedule approved posts:</label>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          id="schedule-datetime"
                          type="datetime-local"
                          value={scheduleTime}
                          onChange={(e) => setScheduleTime(e.target.value)}
                          className="min-h-10 rounded-lg border border-slate-700 bg-slate-900 px-2.5 text-xs text-slate-200"
                        />
                        <button
                          type="button"
                          disabled={approvedReadyCount === 0 || !scheduleTime}
                          onClick={handleSchedule}
                          className="min-h-10 rounded-lg border border-sky-500/40 bg-sky-500/15 px-3 text-xs font-medium text-sky-200 hover:bg-sky-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          Schedule
                        </button>
                      </div>
                    </div>
                  </section>

                  {/* Individual Platform Preview Cards */}
                  <div className="space-y-4">
                    {activePost.platforms.map((variant) => (
                      <PlatformPreviewCard
                        key={variant.id}
                        postId={activePost.id}
                        variant={variant}
                        mediaVariant={activePost.media?.variants_by_platform?.[variant.platform]}
                        thumbnailUrl={activePost.media?.thumbnail_url}
                        fallbackImageUrl={activePost.image_url}
                        apiConfigured={Boolean(health?.platforms?.[variant.platform]?.configured)}
                        linkedInStatus={
                          variant.platform === "linkedin"
                            ? linkedInStatus || health?.platforms?.linkedin
                            : undefined
                        }
                        onReconnectLinkedIn={startLinkedInLogin}
                        onSaveEdit={handleSaveEdit}
                        onToggleApprove={handleToggleApprove}
                      />
                    ))}
                  </div>

                  {/* Sanitized Audit Trail */}
                  {activePost.logs?.length > 0 && (
                    <section
                      aria-label="Campaign audit log"
                      className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4"
                    >
                      <h3 className="mb-2.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                        Activity & Publishing Log
                      </h3>
                      <ul className="space-y-2">
                        {activePost.logs.slice(0, 8).map((entry) => (
                          <li
                            key={entry.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-950/60 px-3 py-2 text-xs"
                          >
                            <div className="flex items-center gap-2">
                              <span
                                className={`h-2 w-2 rounded-full ${
                                  entry.status === "success" ? "bg-emerald-400" : "bg-rose-400"
                                }`}
                                aria-hidden="true"
                              />
                              <span className="font-medium capitalize text-slate-200">
                                {entry.platform} ({entry.action})
                              </span>
                              <span className="text-slate-400">— {entry.detail}</span>
                            </div>
                            <span className="text-[11px] text-slate-500">
                              {new Date(entry.created_at).toLocaleTimeString()}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                </>
              )}
            </div>
          </div>
          </>
        )}
      </main>
    </div>
  );
}
