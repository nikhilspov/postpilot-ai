import {
  AlertTriangle,
  CheckCircle2,
  Link2,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Unlink,
} from "lucide-react";

function resolveLinkedInPresentation(linkedInStatus, linkedInHealth) {
  const source = linkedInStatus?.source || linkedInHealth?.source || "none";
  const oauthConfigured = Boolean(
    linkedInStatus?.oauth_configured ?? linkedInHealth?.oauth_configured
  );
  const signedIn = Boolean(linkedInStatus?.signed_in ?? linkedInHealth?.signed_in);
  const publishingReady = Boolean(
    linkedInStatus?.publishing_ready ?? linkedInHealth?.publishing_ready
  );
  const expired = Boolean(linkedInStatus?.expired ?? linkedInHealth?.expired);
  const decryptError = Boolean(
    linkedInStatus?.decrypt_error ??
      linkedInHealth?.decrypt_error ??
      source === "decrypt_error"
  );
  const missingScopes =
    linkedInStatus?.missing_scopes || linkedInHealth?.missing_scopes || [];
  const reconnectRequired = Boolean(
    linkedInStatus?.reconnect_required ??
      linkedInHealth?.reconnect_required ??
      (expired || decryptError || missingScopes.length > 0)
  );
  const hasOAuthRecord = source === "oauth" || source === "decrypt_error";

  if (!linkedInStatus && !linkedInHealth) {
    return {
      badge: "Checking Status...",
      badgeClasses: "border-slate-700 bg-slate-800 text-slate-300",
      source,
      oauthConfigured,
      hasOAuthRecord: false,
      reconnectRequired: false,
      missingScopes: [],
      publishingReady: false,
    };
  }

  if (decryptError) {
    return {
      badge: "Reconnect Required",
      badgeClasses: "border-rose-500/40 bg-rose-500/15 text-rose-200",
      source: "decrypt_error",
      oauthConfigured,
      hasOAuthRecord: true,
      reconnectRequired: true,
      missingScopes,
      publishingReady: false,
      warningText:
        "Stored LinkedIn credentials could not be decrypted with TOKEN_ENCRYPTION_KEY. Reconnect LinkedIn or disconnect.",
    };
  }

  if (expired) {
    return {
      badge: "Reconnect Required",
      badgeClasses: "border-rose-500/40 bg-rose-500/15 text-rose-200",
      source,
      oauthConfigured,
      hasOAuthRecord: true,
      reconnectRequired: true,
      missingScopes,
      publishingReady: false,
      warningText: "Your LinkedIn OAuth access token has expired. Reconnect to continue publishing.",
    };
  }

  if (signedIn && !publishingReady) {
    return {
      badge: "Signed In — Permission Needed",
      badgeClasses: "border-amber-500/40 bg-amber-500/15 text-amber-200",
      source,
      oauthConfigured,
      hasOAuthRecord: true,
      reconnectRequired: true,
      missingScopes,
      publishingReady: false,
      warningText: `Missing publishing scope: ${
        missingScopes.length ? missingScopes.join(", ") : "w_member_social"
      }. Reconnect and grant publishing access.`,
    };
  }

  if (source === "oauth" && publishingReady) {
    return {
      badge: "Publishing Ready (OAuth)",
      badgeClasses: "border-emerald-500/40 bg-emerald-500/15 text-emerald-200",
      source,
      oauthConfigured,
      hasOAuthRecord: true,
      reconnectRequired: false,
      missingScopes: [],
      publishingReady: true,
    };
  }

  if (source === "env" && publishingReady) {
    return {
      badge: "Connected via .env",
      badgeClasses: "border-sky-500/40 bg-sky-500/15 text-sky-200",
      source,
      oauthConfigured,
      hasOAuthRecord: false,
      reconnectRequired: false,
      missingScopes: [],
      publishingReady: true,
    };
  }

  if (!oauthConfigured) {
    return {
      badge: "OAuth Not Configured",
      badgeClasses: "border-amber-500/30 bg-amber-500/10 text-amber-200",
      source,
      oauthConfigured: false,
      hasOAuthRecord,
      reconnectRequired,
      missingScopes,
      publishingReady: false,
    };
  }

  return {
    badge: "Not Connected",
    badgeClasses: "border-slate-700 bg-slate-800 text-slate-300",
    source,
    oauthConfigured: true,
    hasOAuthRecord: false,
    reconnectRequired: false,
    missingScopes: [],
    publishingReady: false,
  };
}

export function PlatformConnections({
  linkedInStatus,
  healthPlatforms,
  isLoading,
  isDisconnecting,
  statusError,
  onConnectLinkedIn,
  onDisconnectLinkedIn,
  onRefresh,
}) {
  const li = resolveLinkedInPresentation(linkedInStatus, healthPlatforms?.linkedin);
  const fb = healthPlatforms?.facebook;
  const ig = healthPlatforms?.instagram;

  const formattedExpiry = linkedInStatus?.expires_at
    ? new Date(linkedInStatus.expires_at).toLocaleDateString()
    : null;

  return (
    <section
      id="connected-accounts"
      aria-labelledby="connections-heading"
      className="mb-6 rounded-2xl border border-slate-800 bg-slate-900/70 p-4 shadow-lg shadow-black/20 sm:p-5"
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 id="connections-heading" className="text-sm font-semibold text-white sm:text-base">
            Connected Social Accounts
          </h2>
          <p className="text-xs text-slate-400">
            Connect LinkedIn via OAuth or manage server-side platform credentials. Tokens stay encrypted on the backend.
          </p>
        </div>

        <button
          type="button"
          onClick={onRefresh}
          disabled={isLoading}
          className="inline-flex min-h-9 items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-800 disabled:opacity-50"
        >
          {isLoading ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          ) : (
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          )}
          <span>{isLoading ? "Checking..." : "Refresh Connections"}</span>
        </button>
      </div>

      {statusError && (
        <div
          role="alert"
          className="mb-4 flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
        >
          <ShieldAlert className="h-4 w-4 shrink-0 text-rose-400" aria-hidden="true" />
          <span>{statusError}</span>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3.5 md:grid-cols-3">
        {/* LinkedIn OAuth Card */}
        <article className="flex flex-col justify-between rounded-xl border border-sky-500/30 bg-slate-950/65 p-4">
          <div>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span
                  className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-sky-600 text-xs font-bold text-white"
                  aria-hidden="true"
                >
                  in
                </span>
                <div>
                  <h3 className="text-sm font-semibold text-white">LinkedIn</h3>
                  <p className="text-[11px] text-slate-400">
                    {linkedInStatus?.display_name || "OAuth 2.0 + REST API"}
                  </p>
                </div>
              </div>

              <span
                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${li.badgeClasses}`}
              >
                {li.badge}
              </span>
            </div>

            {li.hasOAuthRecord && (
              <dl className="mt-3 space-y-1 rounded-lg border border-slate-800/80 bg-slate-900/60 px-3 py-2 text-[11px] text-slate-300">
                {linkedInStatus?.author_urn && (
                  <div className="flex justify-between gap-2">
                    <dt className="text-slate-500">Account URN</dt>
                    <dd className="truncate font-mono text-slate-200">{linkedInStatus.author_urn}</dd>
                  </div>
                )}
                {linkedInStatus?.scopes?.length > 0 && (
                  <div className="flex justify-between gap-2">
                    <dt className="text-slate-500">Scopes</dt>
                    <dd className="truncate text-slate-200">{linkedInStatus.scopes.join(", ")}</dd>
                  </div>
                )}
                {formattedExpiry && (
                  <div className="flex justify-between gap-2">
                    <dt className="text-slate-500">Expires</dt>
                    <dd className="text-slate-200">{formattedExpiry}</dd>
                  </div>
                )}
              </dl>
            )}

            {li.warningText && (
              <div className="mt-3 flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-2.5 py-2 text-[11px] text-amber-200">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-400" aria-hidden="true" />
                <span>{li.warningText}</span>
              </div>
            )}

            {!li.oauthConfigured && !li.publishingReady && !li.hasOAuthRecord && (
              <p className="mt-3 rounded-lg border border-slate-800 bg-slate-900/60 px-2.5 py-2 text-[11px] leading-relaxed text-slate-400">
                Set <code className="text-slate-200">LINKEDIN_CLIENT_ID</code>,{" "}
                <code className="text-slate-200">LINKEDIN_CLIENT_SECRET</code>,{" "}
                <code className="text-slate-200">LINKEDIN_REDIRECT_URI</code>, and{" "}
                <code className="text-slate-200">TOKEN_ENCRYPTION_KEY</code> in{" "}
                <code className="text-slate-200">backend/.env</code> to enable OAuth login.
              </p>
            )}
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-3">
            {(!li.hasOAuthRecord || li.reconnectRequired) && (
              <button
                type="button"
                disabled={!li.oauthConfigured || isLoading}
                onClick={onConnectLinkedIn}
                className="inline-flex min-h-9 flex-1 items-center justify-center gap-1.5 rounded-xl bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-sky-500 disabled:cursor-not-allowed disabled:bg-slate-800 disabled:text-slate-500"
              >
                <Link2 className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{li.reconnectRequired ? "Reconnect LinkedIn" : "Connect LinkedIn"}</span>
              </button>
            )}

            {li.hasOAuthRecord && (
              <button
                type="button"
                disabled={isDisconnecting || isLoading}
                onClick={onDisconnectLinkedIn}
                className="inline-flex min-h-9 items-center justify-center gap-1.5 rounded-xl border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-200 transition hover:bg-rose-500/20 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isDisconnecting ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <Unlink className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>{isDisconnecting ? "Disconnecting..." : "Disconnect"}</span>
              </button>
            )}
          </div>
        </article>

        {/* Instagram Card (.env readiness preserved) */}
        <article className="flex flex-col justify-between rounded-xl border border-rose-500/30 bg-slate-950/65 p-4">
          <div>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span
                  className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-tr from-amber-500 via-rose-500 to-purple-600 text-xs font-bold text-white"
                  aria-hidden="true"
                >
                  IG
                </span>
                <div>
                  <h3 className="text-sm font-semibold text-white">Instagram</h3>
                  <p className="text-[11px] text-slate-400">Professional Graph API</p>
                </div>
              </div>

              <span
                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                  ig?.configured
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                    : "border-slate-700 bg-slate-800 text-slate-300"
                }`}
              >
                {ig?.configured ? "Configured" : "Not Configured"}
              </span>
            </div>

            {ig?.configured ? (
              <div className="mt-3 flex items-center gap-1.5 text-xs text-emerald-300">
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span>Server-side credentials configured via backend/.env.</span>
              </div>
            ) : (
              <div className="mt-3 rounded-lg border border-slate-800 bg-slate-900/60 px-2.5 py-2 text-[11px] text-slate-400">
                <p className="font-medium text-slate-300">Missing server configuration:</p>
                <p className="mt-1 font-mono text-[11px] text-slate-400">
                  {ig?.missing?.length
                    ? ig.missing.join(", ")
                    : "INSTAGRAM_BUSINESS_ACCOUNT_ID, INSTAGRAM_ACCESS_TOKEN"}
                </p>
              </div>
            )}
          </div>

          <p className="mt-4 border-t border-slate-800/80 pt-3 text-[11px] text-slate-500">
            Managed via backend environment variables.
          </p>
        </article>

        {/* Facebook Card (.env readiness preserved) */}
        <article className="flex flex-col justify-between rounded-xl border border-blue-500/30 bg-slate-950/65 p-4">
          <div>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="flex items-center gap-2.5">
                <span
                  className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-blue-600 text-xs font-bold text-white"
                  aria-hidden="true"
                >
                  f
                </span>
                <div>
                  <h3 className="text-sm font-semibold text-white">Facebook</h3>
                  <p className="text-[11px] text-slate-400">Pages Graph API</p>
                </div>
              </div>

              <span
                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                  fb?.configured
                    ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
                    : "border-slate-700 bg-slate-800 text-slate-300"
                }`}
              >
                {fb?.configured ? "Configured" : "Not Configured"}
              </span>
            </div>

            {fb?.configured ? (
              <div className="mt-3 flex items-center gap-1.5 text-xs text-emerald-300">
                <CheckCircle2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span>Server-side credentials configured via backend/.env.</span>
              </div>
            ) : (
              <div className="mt-3 rounded-lg border border-slate-800 bg-slate-900/60 px-2.5 py-2 text-[11px] text-slate-400">
                <p className="font-medium text-slate-300">Missing server configuration:</p>
                <p className="mt-1 font-mono text-[11px] text-slate-400">
                  {fb?.missing?.length
                    ? fb.missing.join(", ")
                    : "FACEBOOK_PAGE_ID, FACEBOOK_PAGE_ACCESS_TOKEN"}
                </p>
              </div>
            )}
          </div>

          <p className="mt-4 border-t border-slate-800/80 pt-3 text-[11px] text-slate-500">
            Managed via backend environment variables.
          </p>
        </article>
      </div>
    </section>
  );
}
