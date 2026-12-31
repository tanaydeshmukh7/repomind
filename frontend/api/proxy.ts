/**
 * RepoMind Server-Side Vercel Proxy (Node.js Runtime / Web Standard Fetch API)
 *
 * Bridges the public browser SPA on Vercel to the protected FastAPI backend on Render:
 *   Browser -> https://<vercel-app>/api/* (same-origin, NO secrets)
 *           -> Vercel Function /api/proxy (server-side only, injects Authorization: Bearer API_AUTH_TOKEN)
 *           -> https://<render-app>/api/* (FastAPI SecurityMiddleware validates Bearer token)
 *
 * SECURITY GUARANTEES:
 * - Zero secrets exposed to browser bundles (uses server-only BACKEND_API_URL & API_AUTH_TOKEN).
 * - Strict route + HTTP method allowlist (prevents arbitrary forwarding / open proxy / SSRF).
 * - Rejects traversal, double slashes, encoded separators, and non-origin BACKEND_API_URL values.
 * - Fails closed with 503 if BACKEND_API_URL or API_AUTH_TOKEN is missing in production.
 * - Protects privileged/mutating operational routes behind ADMIN_ACCESS_TOKEN (or opt-in
 *   ALLOW_PUBLIC_ADMIN_OPS=true for private deployments behind Vercel Authentication).
 * - Enforces same-origin checks on POST, 1 MB request body limit, and AbortController timeout.
 * - Forwards client IP via X-Forwarded-For so backend rate limiting stays per-user.
 * - Streams response body directly and scrubs secrets from any proxy error/log message.
 */

const PATH_PARAM = '__repomind_path';
const MAX_BODY_BYTES = 1_048_576; // 1 MB
const DEFAULT_TIMEOUT_MS = 55_000;

/** Exact allowlist of RepoMind backend endpoints (public reads & interactive analysis). */
export const ALLOWED_ROUTES: Readonly<Record<string, ReadonlyArray<string>>> = {
  '/api/health': ['GET'],
  '/api/integrations/status': ['GET'],
  '/api/github/rate-limit': ['GET'],
  '/api/repos/analyze': ['POST'],
  '/api/repos/file': ['GET'],
  '/api/explain': ['POST'],
  '/api/bugs/scan': ['POST'],
  '/api/contributions': ['GET'],
  '/api/chat': ['POST'],
  '/api/swarm/state': ['GET'],
  '/api/blackboard/status': ['GET'],
  '/api/blackboard/activity': ['GET'],
  '/api/blackboard/initialize': ['POST'],
  '/api/blackboard/sync': ['POST'],
  '/api/blackboard/activity/resync': ['POST'],
  '/api/supabase/status': ['GET'],
  '/api/supabase/test': ['POST'],
  '/api/irys/status': ['GET'],
  '/api/irys-swarms/status': ['GET'],
  '/api/irys-swarms/test': ['POST'],
  '/api/irys-swarms/run': ['POST'],
  '/api/compare': ['POST'],
};

/**
 * Operational / mutating / cost-bearing routes restricted in public production mode.
 * Requires either:
 *   - Matching `X-Admin-Token` header when `ADMIN_ACCESS_TOKEN` is configured, OR
 *   - Explicit `ALLOW_PUBLIC_ADMIN_OPS=true` (recommended only behind Vercel Deployment Protection).
 */
export const ADMIN_ROUTES: ReadonlySet<string> = new Set([
  '/api/blackboard/initialize',
  '/api/blackboard/sync',
  '/api/blackboard/activity/resync',
  '/api/supabase/test',
  '/api/irys-swarms/test',
  '/api/irys-swarms/run',
]);

const SAFE_RESPONSE_HEADERS = ['content-type', 'retry-after', 'x-request-id'];

function jsonError(status: number, detail: string, extraHeaders?: Record<string, string>): Response {
  return new Response(JSON.stringify({ detail }), {
    status,
    headers: {
      'content-type': 'application/json; charset=utf-8',
      'cache-control': 'no-store',
      'x-content-type-options': 'nosniff',
      ...(extraHeaders || {}),
    },
  });
}

function scrubSecrets(text: string, secrets: Array<string | undefined>): string {
  let out = text || '';
  for (const s of secrets) {
    const clean = (s || '').trim();
    if (clean.length >= 4) {
      out = out.split(clean).join('[REDACTED]');
    }
  }
  return out
    .replace(/bearer\s+[A-Za-z0-9._\-]+/gi, 'Bearer [REDACTED]')
    .replace(/(api[_-]?key|token)=[A-Za-z0-9._\-]+/gi, '$1=[REDACTED]');
}

function constantTimeMatch(provided: string, expected: string): boolean {
  if (!provided || !expected) return false;
  const enc = new TextEncoder();
  const a = enc.encode(provided);
  const b = enc.encode(expected);
  if (a.length !== b.length) {
    // Perform dummy loop to avoid leaking length differences early
    let diff = a.length ^ b.length;
    const len = Math.max(a.length, b.length);
    for (let i = 0; i < len; i++) {
      diff |= (a[i % a.length] ?? 0) ^ (b[i % b.length] ?? 0);
    }
    return diff === 0;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i++) {
    diff |= a[i] ^ b[i];
  }
  return diff === 0;
}

export function validateBackendOrigin(rawUrl: string | undefined, isProd: boolean): URL | null {
  const trimmed = (rawUrl || '').trim().replace(/\/+$/, '');
  if (!trimmed) return null;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    return null;
  }
  if (parsed.pathname && parsed.pathname !== '/') {
    return null;
  }
  const isLoopback = parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1';
  if (isProd) {
    if (parsed.protocol !== 'https:' || isLoopback) {
      return null;
    }
  } else if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    return null;
  }
  return parsed;
}

export function extractAndValidatePath(reqUrl: URL): { path: string | null; error: string | null } {
  const raw = reqUrl.searchParams.get(PATH_PARAM);
  if (!raw) {
    return { path: null, error: 'Endpoint not found.' };
  }
  const lower = raw.toLowerCase();
  if (
    !raw.startsWith('/api/') ||
    raw.includes('..') ||
    raw.includes('\\') ||
    raw.includes('//') ||
    raw.includes('@') ||
    raw.includes('\0') ||
    raw.includes('?') ||
    raw.includes('#') ||
    lower.includes('%2e') ||
    lower.includes('%2f') ||
    lower.includes('%5c')
  ) {
    return { path: null, error: 'Invalid API path.' };
  }
  // Ensure decoded form does not smuggle traversal or separators
  let decoded = raw;
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    return { path: null, error: 'Malformed API path encoding.' };
  }
  if (decoded !== raw || decoded.includes('..') || decoded.includes('\\') || decoded.includes('//')) {
    return { path: null, error: 'Invalid API path.' };
  }
  return { path: raw, error: null };
}

function isOriginAllowed(request: Request, extraOriginsEnv: string | undefined): boolean {
  const origin = request.headers.get('origin');
  if (!origin) return true; // Same-origin non-CORS or server-to-server call
  const cleanOrigin = origin.trim().replace(/\/+$/, '');
  const host = (request.headers.get('x-forwarded-host') || request.headers.get('host') || '').trim();
  if (host) {
    if (cleanOrigin === `https://${host}` || cleanOrigin === `http://${host}`) {
      return true;
    }
  }
  const allowedExtras = (extraOriginsEnv || '')
    .split(',')
    .map((s) => s.trim().replace(/\/+$/, ''))
    .filter(Boolean);
  return allowedExtras.includes(cleanOrigin);
}

function buildForwardedQuery(reqUrl: URL): string {
  const params = new URLSearchParams();
  for (const [k, v] of reqUrl.searchParams.entries()) {
    if (k === PATH_PARAM) continue;
    params.append(k, v);
  }
  const qs = params.toString();
  return qs ? `?${qs}` : '';
}

function resolveClientIp(request: Request): string {
  const xff = request.headers.get('x-forwarded-for') || '';
  const first = xff.split(',')[0]?.trim();
  if (first) return first;
  const realIp = (request.headers.get('x-real-ip') || '').trim();
  return realIp || '';
}

export async function handleProxyRequest(
  request: Request,
  env: Record<string, string | undefined> = process.env,
  fetchImpl: typeof fetch = fetch
): Promise<Response> {
  const method = request.method.toUpperCase();
  const isProd = env.VERCEL_ENV === 'production' || env.NODE_ENV === 'production';

  const reqUrl = new URL(request.url);
  const { path, error: pathErr } = extractAndValidatePath(reqUrl);
  if (!path) {
    return jsonError(pathErr === 'Endpoint not found.' ? 404 : 400, pathErr || 'Invalid API path.');
  }

  const allowedMethods = ALLOWED_ROUTES[path];
  if (!allowedMethods) {
    return jsonError(404, 'API endpoint not found.');
  }
  if (!allowedMethods.includes(method)) {
    return jsonError(405, `Method ${method} not allowed for this endpoint.`, {
      allow: allowedMethods.join(', '),
    });
  }

  // Same-origin CSRF/abuse guard for state-changing POST requests
  if (method === 'POST' && !isOriginAllowed(request, env.PROXY_ALLOWED_ORIGINS)) {
    return jsonError(403, 'Cross-origin request denied.');
  }

  // Validate server-side upstream backend origin (SSRF protection)
  const backendOrigin = validateBackendOrigin(env.BACKEND_API_URL, isProd);
  if (!backendOrigin) {
    console.error('[repomind-proxy] misconfigured BACKEND_API_URL (isProd=%s)', isProd);
    return jsonError(503, 'Backend proxy is not configured.');
  }

  // Enforce fail-closed auth token configuration on server side
  const authToken = (env.API_AUTH_TOKEN || '').trim();
  if (isProd && !authToken) {
    console.error('[repomind-proxy] missing API_AUTH_TOKEN in production');
    return jsonError(503, 'Proxy authentication is not configured.');
  }

  // Protect privileged operational routes against unauthorized public access
  const adminToken = (env.ADMIN_ACCESS_TOKEN || '').trim();
  const allowPublicAdmin = (env.ALLOW_PUBLIC_ADMIN_OPS || '').trim().toLowerCase() === 'true';
  if (ADMIN_ROUTES.has(path)) {
    if (adminToken) {
      const providedAdmin = (request.headers.get('x-admin-token') || '').trim();
      if (!constantTimeMatch(providedAdmin, adminToken)) {
        return jsonError(403, 'Administrator authorization required for this operational endpoint.');
      }
    } else if (isProd && !allowPublicAdmin) {
      return jsonError(403, 'This operational endpoint is restricted in public production mode.');
    }
  }

  // Bound request payload size for POST bodies
  let bodyBuffer: ArrayBuffer | undefined;
  if (method === 'POST') {
    const contentLengthHeader = request.headers.get('content-length');
    if (contentLengthHeader) {
      const declared = Number(contentLengthHeader);
      if (!Number.isFinite(declared) || declared > MAX_BODY_BYTES) {
        return jsonError(413, 'Request body exceeds maximum allowed size (1 MB).');
      }
    }
    bodyBuffer = await request.arrayBuffer();
    if (bodyBuffer.byteLength > MAX_BODY_BYTES) {
      return jsonError(413, 'Request body exceeds maximum allowed size (1 MB).');
    }
  }

  // Construct strict upstream URL solely from validated server origin + allowlisted path
  const upstreamUrl = new URL(`${path}${buildForwardedQuery(reqUrl)}`, backendOrigin.origin);
  if (upstreamUrl.origin !== backendOrigin.origin) {
    return jsonError(400, 'Invalid upstream target.');
  }

  const upstreamHeaders = new Headers();
  const accept = request.headers.get('accept');
  if (accept) upstreamHeaders.set('accept', accept);
  const contentType = request.headers.get('content-type');
  if (contentType && method === 'POST') {
    upstreamHeaders.set('content-type', contentType);
  }
  // Inject backend bearer token server-side only (never trust client Authorization/Cookie)
  if (authToken) {
    upstreamHeaders.set('authorization', `Bearer ${authToken}`);
  }
  const clientIp = resolveClientIp(request);
  if (clientIp) {
    upstreamHeaders.set('x-forwarded-for', clientIp);
  }

  const parsedTimeout = Number(env.PROXY_TIMEOUT_MS || DEFAULT_TIMEOUT_MS);
  const timeoutMs = Number.isFinite(parsedTimeout)
    ? Math.min(Math.max(parsedTimeout, 1_000), 290_000)
    : DEFAULT_TIMEOUT_MS;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const upstreamRes = await fetchImpl(upstreamUrl.toString(), {
      method,
      headers: upstreamHeaders,
      body: method === 'POST' ? bodyBuffer : undefined,
      redirect: 'manual',
      signal: controller.signal,
    });

    const responseHeaders = new Headers();
    for (const h of SAFE_RESPONSE_HEADERS) {
      const val = upstreamRes.headers.get(h);
      if (val) responseHeaders.set(h, val);
    }
    // Never cache proxied API responses at edge CDN
    responseHeaders.set('cache-control', 'no-store');
    responseHeaders.set('x-content-type-options', 'nosniff');

    // Never expose raw upstream redirects or leak backend host
    if (upstreamRes.status >= 300 && upstreamRes.status < 400) {
      return jsonError(502, 'Unexpected upstream redirect rejected.');
    }

    // Stream response body verbatim while preserving HTTP status code
    return new Response(upstreamRes.body, {
      status: upstreamRes.status,
      headers: responseHeaders,
    });
  } catch (err) {
    const isAbort = err instanceof Error && err.name === 'AbortError';
    const rawMsg = err instanceof Error ? err.message : String(err);
    const safeMsg = scrubSecrets(rawMsg, [authToken, adminToken, env.BACKEND_API_URL]);
    console.error('[repomind-proxy] upstream error path=%s status=%s detail=%s', path, isAbort ? 504 : 502, safeMsg);
    return jsonError(
      isAbort ? 504 : 502,
      isAbort ? 'Upstream backend request timed out.' : 'Unable to reach upstream backend service.'
    );
  } finally {
    clearTimeout(timer);
  }
}

export async function GET(request: Request): Promise<Response> {
  return handleProxyRequest(request);
}

export async function POST(request: Request): Promise<Response> {
  return handleProxyRequest(request);
}

export async function PUT(): Promise<Response> {
  return jsonError(405, 'Method PUT not allowed.');
}

export async function PATCH(): Promise<Response> {
  return jsonError(405, 'Method PATCH not allowed.');
}

export async function DELETE(): Promise<Response> {
  return jsonError(405, 'Method DELETE not allowed.');
}
