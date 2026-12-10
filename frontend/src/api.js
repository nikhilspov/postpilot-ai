const JSON_HEADERS = { "Content-Type": "application/json" };

async function handleResponse(res) {
  const text = await res.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!res.ok) {
    const message = data?.detail || data?.message || `Request failed (${res.status})`;
    throw new Error(message);
  }
  return data;
}

export async function fetchHealth() {
  const res = await fetch("/api/health");
  return handleResponse(res);
}

export async function fetchLinkedInAuthStatus() {
  const res = await fetch("/api/auth/linkedin/status");
  return handleResponse(res);
}

export async function disconnectLinkedIn() {
  const res = await fetch("/api/auth/linkedin/disconnect", {
    method: "POST",
  });
  return handleResponse(res);
}

export function startLinkedInLogin() {
  window.location.assign("/api/auth/linkedin/login");
}

export async function listPosts() {
  const res = await fetch("/api/posts");
  return handleResponse(res);
}

export function generatePost(
  {
    topic,
    sourceText,
    platforms,
    tonePreference,
    mediaType,
    aspectPreset,
    cropMode,
    cropFocusX,
    cropFocusY,
    mediaFile,
    videoPosterBlob,
  },
  onUploadProgress
) {
  const formData = new FormData();
  formData.append("topic", topic);
  formData.append("source_text", sourceText);
  formData.append("platforms", JSON.stringify(platforms));
  formData.append("tone_preference", tonePreference);
  formData.append("media_type", mediaType || "none");
  formData.append("aspect_preset", aspectPreset || "auto");
  formData.append("crop_mode", cropMode || "auto");
  formData.append("crop_focus_x", String(cropFocusX ?? 0.5));
  formData.append("crop_focus_y", String(cropFocusY ?? 0.5));

  if (mediaFile && mediaType !== "none") {
    formData.append("media_file", mediaFile);
  }
  if (videoPosterBlob && mediaType === "video") {
    formData.append("video_poster", videoPosterBlob, "poster.jpg");
  }

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/posts/generate");

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && typeof onUploadProgress === "function") {
        const pct = Math.round((event.loaded / event.total) * 100);
        onUploadProgress(pct);
      }
    };

    xhr.onload = () => {
      let data = null;
      if (xhr.responseText) {
        try {
          data = JSON.parse(xhr.responseText);
        } catch {
          data = { detail: xhr.responseText };
        }
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
      } else {
        reject(new Error(data?.detail || data?.message || `Upload failed (${xhr.status})`));
      }
    };

    xhr.onerror = () => reject(new Error("Network error while uploading media."));
    xhr.send(formData);
  });
}

export async function reprocessPostMedia(postId, { aspectPreset, cropMode, cropFocusX, cropFocusY }) {
  const res = await fetch(`/api/posts/${encodeURIComponent(postId)}/media/reprocess`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({
      aspect_preset: aspectPreset,
      crop_mode: cropMode,
      crop_focus_x: cropFocusX,
      crop_focus_y: cropFocusY,
    }),
  });
  return handleResponse(res);
}

export async function savePlatformDraft(postId, platform, { caption, hashtags }) {
  const res = await fetch(`/api/posts/${encodeURIComponent(postId)}/platforms/${platform}`, {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify({ caption, hashtags }),
  });
  return handleResponse(res);
}

export async function setPlatformApproval(postId, platform, approved) {
  const res = await fetch(`/api/posts/${encodeURIComponent(postId)}/platforms/${platform}/approve`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ approved }),
  });
  return handleResponse(res);
}

export async function publishApproved(postId, platforms) {
  const res = await fetch(`/api/posts/${encodeURIComponent(postId)}/publish`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ platforms }),
  });
  return handleResponse(res);
}

export async function schedulePost(postId, { scheduledAt, platforms }) {
  const res = await fetch(`/api/posts/${encodeURIComponent(postId)}/schedule`, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ scheduled_at: scheduledAt, platforms }),
  });
  return handleResponse(res);
}
