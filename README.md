# PostPilot AI

**PostPilot AI** is a full-stack, human-in-the-loop social media publishing studio powered by **Google Gemini**, **FastAPI**, **React**, and **SQLite**.  
Write a single post brief with optional image or video media, generate platform-adapted captions for **LinkedIn**, **Instagram**, and **Facebook**, optimize media per platform, review and edit every preview card, enforce explicit human approval, and publish or schedule through official platform APIs.

---

## Key Features

- **AI Multi-Platform Caption Adaptation:** Uses **Google Gemini** (`gemini-3.5-flash-lite` by default, configurable via `GEMINI_MODEL`) to generate distinct tone, structure, hashtags, and CTAs for LinkedIn, Instagram, and Facebook—including multimodal analysis of attached images and video thumbnails.
- **Dynamic Image Optimization:** Preserves original JPEG/PNG/WebP uploads untouched while generating separate platform-specific variants with aspect-ratio presets (`1:1`, `4:5`, `1.91:1`, `16:9`, or `Auto`), subject-aware automatic cropping, fit-without-cropping (blurred backdrop), or manual focal-point repositioning, plus automatic JPEG conversion for Instagram.
- **Video Upload & Processing:** Supports MP4 and MOV uploads with metadata inspection (`ffprobe` or pure-Python ISO-BMFF fallback), thumbnail extraction, proportional FFmpeg transcoding when FFmpeg is installed, and graceful passthrough with clear diagnostics when FFmpeg is absent.
- **Mandatory Human Approval Gate:** Nothing can be published or scheduled until you explicitly approve each platform card. Editing a caption or re-cropping an image automatically resets approval so unreviewed changes never go live.
- **Honest Status & Audit Trail:** Tracks `draft`, `awaiting_approval`, `scheduled`, `publishing`, `published`, `partially_published`, and `failed` in SQLite with timestamped `publish_logs`. Missing credentials or API errors fail cleanly and never fake a successful post.
- **Privacy-First Media & Secrets:** All API keys and OAuth tokens stay server-side in `backend/.env`. Public media URLs (`/api/public-media/{token}`) are gated behind explicit user approval.

---

## Supported Platforms & Official APIs

| Platform | Supported Media | Official API Integration |
| :--- | :--- | :--- |
| **LinkedIn** | Text, Image (JPEG/PNG ≤ 5 MB), Video (MP4) | LinkedIn versioned REST APIs (`/rest/posts`, `/rest/images`, `/rest/videos` chunked upload & finalization) |
| **Instagram** | Image (sRGB JPEG, `4:5`–`1.91:1`), Reels Video | Meta Instagram Graph API (`v21.0` container creation, status polling, and `media_publish`, requiring HTTPS `PUBLIC_BASE_URL`) |
| **Facebook** | Text, Photo, Video (direct & resumable) | Meta Facebook Pages Graph API (`v21.0` `/feed`, `/photos`, and 3-phase resumable `/videos` for larger files) |

---

## Technology Stack

- **Frontend:** React 19, Vite 6, Tailwind CSS v4, Lucide React
- **Backend:** Python 3.11+, FastAPI, Uvicorn, Pydantic, HTTPX
- **AI:** Google Gemini API (`google-genai` SDK)
- **Media Processing:** Pillow (image optimization & saliency crop), FFmpeg / FFprobe (optional video transcoding & thumbnails, with pure-Python MP4/MOV header fallback)
- **Database:** SQLite (`backend/data/postpilot.db`, created automatically at runtime)

---

## Project Architecture

```text
postpilot-ai/
├── .gitignore                        # Excludes .env, .venv, node_modules, dist, DBs, uploads, caches
├── README.md
├── backend/
│   ├── .env.example                  # Safe environment variable template (no real secrets)
│   ├── requirements.txt              # Python dependencies
│   ├── app/
│   │   ├── main.py                   # FastAPI routes, media endpoints, background scheduler
│   │   ├── config.py                 # Server-side env config & cached tool discovery
│   │   ├── db.py                     # SQLite schema, migrations & audit logging
│   │   ├── schemas.py                # Request/response validation schemas
│   │   ├── adapters/                 # Independent official platform adapters
│   │   │   ├── base.py
│   │   │   ├── linkedin.py           # LinkedIn REST Posts, Images & Videos API
│   │   │   ├── instagram.py          # Instagram Graph API (Images & Reels)
│   │   │   └── facebook.py           # Facebook Pages Graph API (Text, Photos, Resumable Video)
│   │   └── services/
│   │       ├── gemini_service.py     # Gemini caption generation & API error classification
│   │       ├── image_optimizer.py    # Subject-aware crop, fit, resize & compression
│   │       ├── video_processor.py    # MP4/MOV inspection, thumbnails & FFmpeg transcoding
│   │       ├── media_tools.py        # Cross-platform FFmpeg/FFprobe discovery & diagnostics
│   │       └── publishing_service.py # Approval enforcement, publishing & scheduling
│   └── tests/                        # Unit tests (mocked external APIs)
│       ├── test_image_optimizer.py
│       ├── test_media_tools.py
│       ├── test_stage1.py
│       ├── test_stage2_adapters.py
│       └── test_video_processor.py
└── frontend/
    ├── index.html
    ├── package.json
    ├── vite.config.js                # Proxies /api to FastAPI backend on port 8001
    └── src/
        ├── App.jsx
        ├── api.js
        ├── index.css
        ├── main.jsx
        └── components/
            ├── ComposerForm.jsx
            ├── HistoryPanel.jsx
            ├── PlatformPreviewCard.jsx
            └── StatusBadge.jsx
```

---

## Installation & Environment Setup

### Prerequisites
- **Python 3.11+** (`python --version`)
- **Node.js LTS 20+** (`node --version` and `npm --version`)
- **Google Gemini API Key** from [Google AI Studio](https://aistudio.google.com/apikey)
- **FFmpeg (Optional, recommended for video transcoding & frame thumbnails):**
  - **Windows:** `winget install Gyan.FFmpeg`
  - **macOS:** `brew install ffmpeg`
  - **Ubuntu/Debian:** `sudo apt install ffmpeg`

### 1. Clone & Configure Backend Environment
From the repository root (`postpilot-ai/`):

```powershell
cd backend
Copy-Item .env.example .env
```
*(On macOS/Linux, run `cp .env.example .env`.)*

Edit `backend/.env` and set your Gemini API key:
```env
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
```

> **Optional Live Publishing Credentials:**  
> AI caption generation, media optimization, previews, and approvals work immediately with only `GEMINI_API_KEY`. When you are ready to publish live:
> - **LinkedIn:** Set `LINKEDIN_ACCESS_TOKEN` (OAuth token with `w_member_social` scope), `LINKEDIN_AUTHOR_URN` (`urn:li:person:...`), and `LINKEDIN_API_VERSION` (`202504`).
> - **Facebook Pages:** Set `FACEBOOK_PAGE_ID` and `FACEBOOK_PAGE_ACCESS_TOKEN` (`pages_manage_posts`, `pages_read_engagement`).
> - **Instagram Professional:** Set `INSTAGRAM_BUSINESS_ACCOUNT_ID`, `INSTAGRAM_ACCESS_TOKEN`, and a public HTTPS `PUBLIC_BASE_URL` reachable by Meta's servers.

### 2. Install Backend Dependencies (Windows PowerShell)
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```
*(On macOS/Linux: `python3 -m venv .venv && ./.venv/bin/python -m pip install -r requirements.txt`.)*

### 3. Install Frontend Dependencies
```powershell
cd frontend
npm install
```

---

## Usage

### Run Locally (2 Terminals)

**Terminal 1 — Start the FastAPI Backend (`http://127.0.0.1:8001`):**
```powershell
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload
```

**Terminal 2 — Start the React Dashboard (`http://localhost:5173`):**
```powershell
cd frontend
npm run dev
```

Open **http://localhost:5173** in your browser.  
Check backend readiness anytime at **http://127.0.0.1:8001/api/health**.

### Typical Workflow
1. **Compose:** Enter a topic, brief, and tone; select **LinkedIn**, **Instagram**, and/or **Facebook**; choose **Text Only**, **Image**, or **Video** and drag-and-drop media.
2. **Optimize & Generate:** Adjust aspect ratio (`1:1`, `4:5`, `1.91:1`, `16:9`, `Auto`) and crop mode (`Automatic`, `Fit Without Cropping`, `Manual`), then click **Optimize Media & Generate Captions**.
3. **Review & Approve:** Inspect each platform's tailored caption and optimized media preview, edit if needed, and click **Approve Caption** on each card you want to publish.
4. **Publish or Schedule:** Click **Publish Approved** for immediate official API publishing or choose a future time to schedule.

### Run Automated Tests & Production Build
```powershell
cd backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

cd ..\frontend
npm run build
```

---

## Security Practices
- Never commit `backend/.env`, OAuth tokens, SQLite databases (`backend/data/`), or uploaded media (`backend/uploads/`).
- All secrets remain strictly on the backend and are never logged or sent to the browser.
- Uploaded filenames are validated against strict allowlists to prevent path traversal, and `/api/public-media/{token}` refuses access (`403`) unless the matching platform draft has been explicitly approved.

---

## Deployment Guide

### Backend (Render / Railway / Fly.io)
1. Deploy `backend/` as a Python web service with start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
2. Configure environment variables (`GEMINI_API_KEY`, `GEMINI_MODEL=gemini-3.5-flash-lite`, `FRONTEND_ORIGIN`, `PUBLIC_BASE_URL`, and social OAuth tokens).
3. Mount persistent storage for `DATABASE_PATH` and `UPLOAD_DIR`.

### Frontend (Vercel / Netlify)
1. Deploy `frontend/` using build command `npm run build` and output directory `dist`.
2. Proxy `/api/*` requests to your deployed FastAPI backend URL.
