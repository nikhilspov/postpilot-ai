import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Crop,
  FileText,
  Film,
  ImagePlus,
  Sparkles,
  Trash2,
  UploadCloud,
} from "lucide-react";

const PLATFORMS = [
  {
    id: "linkedin",
    name: "LinkedIn",
    hint: "Text, Image & Video",
    badge: "in",
    badgeBg: "bg-sky-600",
  },
  {
    id: "instagram",
    name: "Instagram",
    hint: "JPEG Image or Reels",
    badge: "IG",
    badgeBg: "bg-gradient-to-tr from-amber-500 via-rose-500 to-purple-600",
  },
  {
    id: "facebook",
    name: "Facebook",
    hint: "Text, Photo & Video",
    badge: "f",
    badgeBg: "bg-blue-600",
  },
];

const TONES = [
  { id: "auto", label: "Smart Auto (Platform-Native)" },
  { id: "professional", label: "Professional & Executive" },
  { id: "energetic", label: "Energetic & Bold" },
  { id: "storytelling", label: "Warm & Storytelling" },
];

const ASPECT_PRESETS = [
  { id: "auto", label: "Auto (Best per Platform)", cssAspect: "aspect-video" },
  { id: "1:1", label: "Square (1:1)", cssAspect: "aspect-square" },
  { id: "4:5", label: "Portrait (4:5)", cssAspect: "aspect-[4/5]" },
  { id: "1.91:1", label: "Landscape (1.91:1)", cssAspect: "aspect-[1.91/1]" },
  { id: "16:9", label: "Wide (16:9)", cssAspect: "aspect-video" },
];

const CROP_MODES = [
  { id: "auto", label: "Automatic Crop (Subject-Aware)" },
  { id: "fit", label: "Fit Without Cropping" },
  { id: "manual", label: "Manual Crop & Reposition" },
];

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function getPlatformConnectionMeta(platId, platformReadiness, linkedInStatus) {
  if (platId !== "linkedin") {
    const apiReady = platformReadiness?.[platId]?.configured;
    return apiReady
      ? { text: "API connected", className: "text-emerald-400" }
      : { text: "API not configured", className: "text-slate-500" };
  }

  const liHealth = platformReadiness?.linkedin;
  const source = linkedInStatus?.source || liHealth?.source || "none";
  const signedIn = Boolean(linkedInStatus?.signed_in ?? liHealth?.signed_in);
  const publishingReady = Boolean(
    linkedInStatus?.publishing_ready ?? liHealth?.publishing_ready ?? liHealth?.configured
  );
  const expired = Boolean(linkedInStatus?.expired ?? liHealth?.expired);
  const decryptError = Boolean(
    linkedInStatus?.decrypt_error ?? liHealth?.decrypt_error ?? source === "decrypt_error"
  );
  const missingScopes =
    linkedInStatus?.missing_scopes || liHealth?.missing_scopes || [];

  if (decryptError || expired) {
    return { text: "Reconnect required", className: "text-rose-400" };
  }
  if (signedIn && !publishingReady && missingScopes.length > 0) {
    return { text: "Missing permission", className: "text-amber-400" };
  }
  if (source === "oauth" && publishingReady) {
    return { text: "OAuth connected", className: "text-emerald-400" };
  }
  if (source === "env" && publishingReady) {
    return { text: "Environment connected", className: "text-emerald-400" };
  }
  return { text: "Not connected", className: "text-slate-500" };
}

export function ComposerForm({
  onGenerate,
  isGenerating,
  uploadProgress,
  platformReadiness,
  linkedInStatus,
  geminiConfigured,
  ffmpegAvailable,
}) {
  const [topic, setTopic] = useState("");
  const [sourceText, setSourceText] = useState("");
  const [tonePreference, setTonePreference] = useState("auto");
  const [selectedPlatforms, setSelectedPlatforms] = useState(["linkedin", "instagram", "facebook"]);
  const [mediaType, setMediaType] = useState("image"); // 'none' | 'image' | 'video'
  const [mediaFile, setMediaFile] = useState(null);
  const [mediaPreviewUrl, setMediaPreviewUrl] = useState(null);
  const [mediaMeta, setMediaMeta] = useState(null); // { width, height, duration, size, type }
  const [videoPosterBlob, setVideoPosterBlob] = useState(null);

  const [aspectPreset, setAspectPreset] = useState("auto");
  const [cropMode, setCropMode] = useState("auto");
  const [cropFocusX, setCropFocusX] = useState(0.5);
  const [cropFocusY, setCropFocusY] = useState(0.5);

  const [isDragging, setIsDragging] = useState(false);
  const [formError, setFormError] = useState("");
  const fileInputRef = useRef(null);
  const videoRef = useRef(null);

  useEffect(() => {
    return () => {
      if (mediaPreviewUrl) URL.revokeObjectURL(mediaPreviewUrl);
    };
  }, [mediaPreviewUrl]);

  const clearMedia = () => {
    if (mediaPreviewUrl) URL.revokeObjectURL(mediaPreviewUrl);
    setMediaFile(null);
    setMediaPreviewUrl(null);
    setMediaMeta(null);
    setVideoPosterBlob(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const handleMediaTypeChange = (nextType) => {
    setFormError("");
    if (nextType !== mediaType) {
      clearMedia();
      setMediaType(nextType);
    }
  };

  const togglePlatform = (platformId) => {
    setFormError("");
    setSelectedPlatforms((prev) =>
      prev.includes(platformId)
        ? prev.filter((item) => item !== platformId)
        : [...prev, platformId]
    );
  };

  const processSelectedFile = (file) => {
    setFormError("");
    if (!file) return;

    if (mediaType === "image") {
      const validTypes = ["image/jpeg", "image/png", "image/webp"];
      if (!validTypes.includes(file.type)) {
        setFormError("Unsupported image format. Choose JPG, PNG, or WebP.");
        return;
      }
      if (file.size > 8 * 1024 * 1024) {
        setFormError("Image must be 8 MB or smaller.");
        return;
      }
      if (mediaPreviewUrl) URL.revokeObjectURL(mediaPreviewUrl);
      const url = URL.createObjectURL(file);
      setMediaFile(file);
      setMediaPreviewUrl(url);
      setVideoPosterBlob(null);

      const probe = new Image();
      probe.onload = () => {
        setMediaMeta({
          width: probe.naturalWidth,
          height: probe.naturalHeight,
          aspectRatio: Number((probe.naturalWidth / Math.max(probe.naturalHeight, 1)).toFixed(2)),
          size: file.size,
          mime: file.type,
        });
      };
      probe.src = url;
    } else if (mediaType === "video") {
      const validVideo =
        file.type === "video/mp4" ||
        file.type === "video/quicktime" ||
        /\.(mp4|mov)$/i.test(file.name);
      if (!validVideo) {
        setFormError("Unsupported video format. Please upload an MP4 or MOV video.");
        return;
      }
      if (file.size > 150 * 1024 * 1024) {
        setFormError("Video must be 150 MB or smaller.");
        return;
      }
      if (mediaPreviewUrl) URL.revokeObjectURL(mediaPreviewUrl);
      const url = URL.createObjectURL(file);
      setMediaFile(file);
      setMediaPreviewUrl(url);
      setMediaMeta({ size: file.size, mime: file.type || "video/mp4" });
    }
  };

  const handleVideoLoadedMetadata = () => {
    const vid = videoRef.current;
    if (!vid) return;
    const w = vid.videoWidth;
    const h = vid.videoHeight;
    const dur = Number.isFinite(vid.duration) ? Number(vid.duration.toFixed(1)) : null;
    setMediaMeta((prev) => ({
      ...(prev || {}),
      width: w,
      height: h,
      aspectRatio: w && h ? Number((w / h).toFixed(2)) : null,
      duration: dur,
    }));

    // Capture a lightweight poster frame if browser can seek briefly
    try {
      const targetSeek = dur && dur > 1 ? 0.5 : 0.0;
      const onSeeked = () => {
        try {
          const canvas = document.createElement("canvas");
          canvas.width = Math.min(w || 640, 960);
          canvas.height = Math.round(canvas.width * ((h || 360) / (w || 640)));
          const ctx = canvas.getContext("2d");
          ctx.drawImage(vid, 0, 0, canvas.width, canvas.height);
          canvas.toBlob((blob) => {
            if (blob) setVideoPosterBlob(blob);
          }, "image/jpeg", 0.85);
        } catch {
          // Ignore canvas errors on unsupported codecs
        }
        vid.removeEventListener("seeked", onSeeked);
      };
      vid.addEventListener("seeked", onSeeked);
      vid.currentTime = targetSeek;
    } catch {
      // Optional poster capture
    }
  };

  const handleCropAreaPointer = (e) => {
    if (cropMode !== "manual") return;
    const rect = e.currentTarget.getBoundingClientRect();
    const x = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    const y = Math.min(1, Math.max(0, (e.clientY - rect.top) / rect.height));
    setCropFocusX(Number(x.toFixed(2)));
    setCropFocusY(Number(y.toFixed(2)));
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    setFormError("");

    if (topic.trim().length < 2) {
      setFormError("Please enter a short topic (at least 2 characters).");
      return;
    }
    if (sourceText.trim().length < 5) {
      setFormError("Please write a brief or draft message (at least 5 characters).");
      return;
    }
    if (selectedPlatforms.length === 0) {
      setFormError("Select at least one target platform.");
      return;
    }
    if (mediaType !== "none" && !mediaFile) {
      setFormError(`Please upload a ${mediaType} file or switch Media Type to Text Only.`);
      return;
    }

    onGenerate({
      topic: topic.trim(),
      sourceText: sourceText.trim(),
      platforms: selectedPlatforms,
      tonePreference,
      mediaType,
      aspectPreset,
      cropMode,
      cropFocusX,
      cropFocusY,
      mediaFile,
      videoPosterBlob,
    });
  };

  const fillExample = () => {
    setTopic("PostPilot AI Media Engine Launch");
    setSourceText(
      "PostPilot AI now optimizes every image and video separately for LinkedIn, Instagram, and Facebook—preserving subject focus, enforcing official API ratios, and requiring human approval before anything goes live."
    );
    setSelectedPlatforms(["linkedin", "instagram", "facebook"]);
    setFormError("");
  };

  const activeAspectObj = ASPECT_PRESETS.find((p) => p.id === aspectPreset) || ASPECT_PRESETS[0];
  const needsInstagramMediaHint = selectedPlatforms.includes("instagram") && mediaType === "none";
  const shortVideoWarning =
    mediaType === "video" &&
    mediaMeta?.duration !== undefined &&
    mediaMeta?.duration !== null &&
    mediaMeta.duration < 3;

  return (
    <section
      aria-labelledby="composer-heading"
      className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 shadow-xl shadow-black/20 backdrop-blur sm:p-6"
    >
      <div className="mb-5 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="composer-heading" className="text-lg font-semibold text-white">
            1. Content & Media Composer
          </h2>
          <p className="text-sm text-slate-400">
            Craft one post, optimize media per platform, and generate tailored captions.
          </p>
        </div>
        <button
          type="button"
          onClick={fillExample}
          className="min-h-10 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-indigo-300 transition hover:border-indigo-500/60 hover:bg-slate-800"
        >
          Fill Demo Prompt
        </button>
      </div>

      {!geminiConfigured && (
        <div
          role="status"
          className="mb-4 flex items-start gap-2.5 rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden="true" />
          <div>
            <p className="font-semibold">Gemini API key needed in backend/.env</p>
            <p className="mt-0.5 text-amber-200/80">
              Add <code className="rounded bg-black/30 px-1 py-0.5">GEMINI_API_KEY</code> to{" "}
              <code className="rounded bg-black/30 px-1 py-0.5">postpilot-ai/backend/.env</code>.
            </p>
          </div>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-5" noValidate>
        {/* Topic */}
        <div>
          <label htmlFor="post-topic" className="mb-1.5 block text-sm font-medium text-slate-200">
            Campaign / Post Topic <span className="text-rose-400" aria-hidden="true">*</span>
          </label>
          <input
            id="post-topic"
            name="topic"
            type="text"
            required
            minLength={2}
            maxLength={200}
            value={topic}
            onChange={(e) => setTopic(e.target.value)}
            placeholder="e.g., Launching PostPilot AI Media Studio"
            className="field-control min-h-12 w-full rounded-xl border border-slate-700 bg-slate-950/80 px-3.5 py-2.5 text-slate-100 placeholder-slate-500 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
          />
          <p className="field-error mt-1.5 items-center gap-1 text-xs text-rose-400">
            <AlertCircle className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Enter a topic of at least 2 characters.</span>
          </p>
        </div>

        {/* Source Brief */}
        <div>
          <div className="mb-1.5 flex items-center justify-between">
            <label htmlFor="post-source" className="block text-sm font-medium text-slate-200">
              Core Message / Rough Notes <span className="text-rose-400" aria-hidden="true">*</span>
            </label>
            <span className="text-xs text-slate-500">{sourceText.length}/5000</span>
          </div>
          <textarea
            id="post-source"
            name="source_text"
            required
            minLength={5}
            maxLength={5000}
            rows={4}
            value={sourceText}
            onChange={(e) => setSourceText(e.target.value)}
            placeholder="Describe what you want to announce, key takeaways, or call to action..."
            className="field-control w-full rounded-xl border border-slate-700 bg-slate-950/80 px-3.5 py-2.5 text-slate-100 placeholder-slate-500 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
          />
          <p className="field-error mt-1.5 items-center gap-1 text-xs text-rose-400">
            <AlertCircle className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Enter at least 5 characters describing your post.</span>
          </p>
        </div>

        {/* Tone */}
        <div>
          <label htmlFor="tone-select" className="mb-1.5 block text-sm font-medium text-slate-200">
            Voice & Tone Preference
          </label>
          <select
            id="tone-select"
            name="tone_preference"
            value={tonePreference}
            onChange={(e) => setTonePreference(e.target.value)}
            className="min-h-12 w-full rounded-xl border border-slate-700 bg-slate-950/80 px-3.5 py-2.5 text-slate-100 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
          >
            {TONES.map((t) => (
              <option key={t.id} value={t.id}>
                {t.label}
              </option>
            ))}
          </select>
        </div>

        {/* Target Platforms */}
        <fieldset>
          <legend className="mb-2 text-sm font-medium text-slate-200">
            Target Platforms <span className="text-rose-400" aria-hidden="true">*</span>
          </legend>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
            {PLATFORMS.map((plat) => {
              const checked = selectedPlatforms.includes(plat.id);
              const statusMeta = getPlatformConnectionMeta(
                plat.id,
                platformReadiness,
                linkedInStatus
              );
              return (
                <label
                  key={plat.id}
                  className="choice-card flex min-h-14 cursor-pointer items-start gap-2.5 rounded-xl bg-slate-950/60 p-3"
                >
                  <input
                    type="checkbox"
                    name="platforms"
                    value={plat.id}
                    checked={checked}
                    onChange={() => togglePlatform(plat.id)}
                    className="mt-1 h-4 w-4 rounded border-slate-600 accent-indigo-500"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`inline-flex h-5 w-5 items-center justify-center rounded text-[10px] font-bold text-white ${plat.badgeBg}`}
                        aria-hidden="true"
                      >
                        {plat.badge}
                      </span>
                      <span className="text-sm font-semibold text-white">{plat.name}</span>
                    </div>
                    <p className="mt-0.5 text-xs text-slate-400">{plat.hint}</p>
                    <p className={`mt-1 text-[11px] font-medium ${statusMeta.className}`}>
                      {statusMeta.text}
                    </p>
                  </div>
                </label>
              );
            })}
          </div>
        </fieldset>

        {/* Media Type Selector */}
        <fieldset>
          <legend className="mb-2 text-sm font-medium text-slate-200">Media Type</legend>
          <div className="grid grid-cols-3 gap-2">
            {[
              { id: "none", label: "Text Only", Icon: FileText },
              { id: "image", label: "Image", Icon: ImagePlus },
              { id: "video", label: "Video", Icon: Film },
            ].map(({ id, label, Icon }) => (
              <label
                key={id}
                className="choice-card flex min-h-12 cursor-pointer items-center justify-center gap-2 rounded-xl bg-slate-950/60 px-3 py-2 text-xs font-semibold text-slate-200"
              >
                <input
                  type="radio"
                  name="media_type"
                  value={id}
                  checked={mediaType === id}
                  onChange={() => handleMediaTypeChange(id)}
                  className="sr-only"
                />
                <Icon className="h-4 w-4 text-indigo-400" aria-hidden="true" />
                <span>{label}</span>
              </label>
            ))}
          </div>
        </fieldset>

        {needsInstagramMediaHint && (
          <p className="text-xs text-amber-300/90">
            Note: Instagram Graph API requires an image or Reels video for publishing (text-only posts are blocked on Instagram).
          </p>
        )}

        {/* Drag-and-Drop Media Uploader */}
        {mediaType !== "none" && (
          <div className="space-y-3">
            {!mediaPreviewUrl ? (
              <label
                htmlFor="post-media"
                onDragOver={(e) => {
                  e.preventDefault();
                  setIsDragging(true);
                }}
                onDragLeave={() => setIsDragging(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setIsDragging(false);
                  const dropped = e.dataTransfer.files?.[0];
                  processSelectedFile(dropped);
                }}
                className={`flex min-h-28 cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed px-4 py-5 text-center transition ${
                  isDragging
                    ? "border-indigo-400 bg-indigo-500/15"
                    : "border-slate-700 bg-slate-950/50 hover:border-indigo-500/70 hover:bg-slate-900/80"
                }`}
              >
                <UploadCloud className="mb-2 h-7 w-7 text-indigo-400" aria-hidden="true" />
                <span className="text-sm font-medium text-slate-200">
                  Drag & drop a {mediaType === "video" ? "MP4 / MOV video" : "JPG / PNG / WebP image"} or click to browse
                </span>
                <span className="mt-1 text-xs text-slate-500">
                  {mediaType === "video"
                    ? "Max 150 MB • Dimensions, duration & thumbnail auto-detected"
                    : "Max 8 MB • Original preserved + platform-optimized variants created"}
                </span>
                <input
                  ref={fileInputRef}
                  id="post-media"
                  name="media_file"
                  type="file"
                  accept={
                    mediaType === "video"
                      ? "video/mp4,video/quicktime,.mp4,.mov"
                      : "image/jpeg,image/png,image/webp"
                  }
                  onChange={(e) => processSelectedFile(e.target.files?.[0])}
                  className="sr-only"
                />
              </label>
            ) : (
              <div className="overflow-hidden rounded-xl border border-slate-700 bg-slate-950">
                {mediaType === "image" ? (
                  <div
                    onClick={handleCropAreaPointer}
                    title={
                      cropMode === "manual"
                        ? "Click anywhere on the preview to set crop focal point"
                        : undefined
                    }
                    className={`relative mx-auto w-full overflow-hidden bg-slate-900 ${
                      aspectPreset === "auto" ? "max-h-64" : `${activeAspectObj.cssAspect} max-h-72`
                    } ${cropMode === "manual" ? "cursor-crosshair" : ""}`}
                  >
                    <img
                      src={mediaPreviewUrl}
                      alt="Uploaded preview"
                      style={{
                        objectPosition: `${cropFocusX * 100}% ${cropFocusY * 100}%`,
                      }}
                      className={`h-full w-full ${
                        cropMode === "fit" ? "object-contain p-2" : "object-cover"
                      }`}
                    />
                    {cropMode === "manual" && (
                      <span
                        style={{
                          left: `${cropFocusX * 100}%`,
                          top: `${cropFocusY * 100}%`,
                        }}
                        className="pointer-events-none absolute h-5 w-5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-indigo-500/80 shadow"
                      />
                    )}
                  </div>
                ) : (
                  <video
                    ref={videoRef}
                    src={mediaPreviewUrl}
                    controls
                    playsInline
                    preload="metadata"
                    onLoadedMetadata={handleVideoLoadedMetadata}
                    className="max-h-64 w-full bg-black"
                  />
                )}

                {/* Detected Metadata Bar */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 bg-slate-900/90 px-3 py-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2 text-slate-300">
                    <span className="max-w-44 truncate font-medium">{mediaFile?.name}</span>
                    {mediaMeta?.width && mediaMeta?.height && (
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-indigo-300">
                        {mediaMeta.width}×{mediaMeta.height}
                      </span>
                    )}
                    {mediaMeta?.duration != null && (
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-sky-300">
                        {mediaMeta.duration}s
                      </span>
                    )}
                    {mediaMeta?.size && (
                      <span className="text-[11px] text-slate-400">{formatBytes(mediaMeta.size)}</span>
                    )}
                  </div>

                  <button
                    type="button"
                    onClick={clearMedia}
                    className="inline-flex min-h-8 items-center gap-1 rounded-lg px-2 text-xs font-medium text-rose-300 hover:bg-rose-500/15"
                  >
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    Remove
                  </button>
                </div>
              </div>
            )}

            {/* Image Aspect Ratio & Crop Controls */}
            {mediaType === "image" && mediaPreviewUrl && (
              <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-indigo-300">
                  <Crop className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Image Optimization & Crop Controls</span>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div>
                    <label
                      htmlFor="aspect-preset"
                      className="mb-1 block text-xs font-medium text-slate-300"
                    >
                      Aspect Ratio Preset
                    </label>
                    <select
                      id="aspect-preset"
                      value={aspectPreset}
                      onChange={(e) => setAspectPreset(e.target.value)}
                      className="min-h-10 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 text-xs text-slate-100"
                    >
                      {ASPECT_PRESETS.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label
                      htmlFor="crop-mode"
                      className="mb-1 block text-xs font-medium text-slate-300"
                    >
                      Crop Strategy
                    </label>
                    <select
                      id="crop-mode"
                      value={cropMode}
                      onChange={(e) => setCropMode(e.target.value)}
                      className="min-h-10 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 text-xs text-slate-100"
                    >
                      {CROP_MODES.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.label}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                {cropMode === "manual" && (
                  <div className="grid grid-cols-1 gap-3 pt-1 sm:grid-cols-2">
                    <div>
                      <label htmlFor="focus-x" className="mb-1 flex justify-between text-[11px] text-slate-400">
                        <span>Horizontal Focus (X)</span>
                        <span>{Math.round(cropFocusX * 100)}%</span>
                      </label>
                      <input
                        id="focus-x"
                        type="range"
                        min="0"
                        max="1"
                        step="0.05"
                        value={cropFocusX}
                        onChange={(e) => setCropFocusX(parseFloat(e.target.value))}
                        className="w-full accent-indigo-500"
                      />
                    </div>
                    <div>
                      <label htmlFor="focus-y" className="mb-1 flex justify-between text-[11px] text-slate-400">
                        <span>Vertical Focus (Y)</span>
                        <span>{Math.round(cropFocusY * 100)}%</span>
                      </label>
                      <input
                        id="focus-y"
                        type="range"
                        min="0"
                        max="1"
                        step="0.05"
                        value={cropFocusY}
                        onChange={(e) => setCropFocusY(parseFloat(e.target.value))}
                        className="w-full accent-indigo-500"
                      />
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* Video Warnings / FFmpeg Status */}
            {mediaType === "video" && (
              <div className="space-y-1.5 text-xs">
                {!ffmpegAvailable && (
                  <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-amber-200">
                    FFmpeg is not installed on the server. MP4 videos are validated and passed through directly without silent cropping; install FFmpeg for automatic transcoding.
                  </p>
                )}
                {shortVideoWarning && (
                  <p className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-rose-200">
                    Video is shorter than 3 seconds—LinkedIn and Instagram Reels require at least 3 seconds.
                  </p>
                )}
              </div>
            )}
          </div>
        )}

        {/* Upload Progress Bar */}
        {isGenerating && (
          <div className="space-y-1.5 rounded-xl border border-indigo-500/30 bg-indigo-500/10 p-3">
            <div className="flex justify-between text-xs font-medium text-indigo-200">
              <span>
                {uploadProgress < 100
                  ? "Uploading media..."
                  : "Optimizing platform variants & generating AI captions..."}
              </span>
              <span>{uploadProgress}%</span>
            </div>
            <progress
              value={uploadProgress}
              max="100"
              className="h-2 w-full overflow-hidden rounded-full accent-indigo-500"
            />
          </div>
        )}

        {formError && (
          <div
            role="alert"
            className="flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-sm text-rose-200"
          >
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
            <span>{formError}</span>
          </div>
        )}

        <button
          type="submit"
          disabled={isGenerating}
          className="flex min-h-12 w-full items-center justify-center gap-2 rounded-xl bg-indigo-600 px-5 py-3 text-sm font-semibold text-white shadow-lg shadow-indigo-600/25 transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-60"
        >
          <Sparkles className={`h-4 w-4 ${isGenerating ? "animate-pulse" : ""}`} aria-hidden="true" />
          <span>{isGenerating ? "Processing & Generating..." : "Optimize Media & Generate Captions"}</span>
        </button>
      </form>
    </section>
  );
}
