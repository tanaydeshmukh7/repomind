import assert from 'node:assert/strict';
import test from 'node:test';

import {
  ADMIN_ROUTES,
  extractAndValidatePath,
  handleProxyRequest,
  validateBackendOrigin,
} from '../api/proxy.ts';

const PROD_ENV = {
  VERCEL_ENV: 'production',
  BACKEND_API_URL: 'https://repomind-api.onrender.com',
  API_AUTH_TOKEN: 'super_secret_service_token_999',
};

test('validates strict backend origins and rejects SSRF targets', () => {
  assert.ok(validateBackendOrigin('https://repomind-api.onrender.com', true));
  assert.ok(validateBackendOrigin('https://repomind-api.onrender.com/', true));
  assert.equal(validateBackendOrigin('http://repomind-api.onrender.com', true), null);
  assert.equal(validateBackendOrigin('http://localhost:8000', true), null);
  assert.equal(validateBackendOrigin('https://user:pass@repomind-api.onrender.com', true), null);
  assert.equal(validateBackendOrigin('https://repomind-api.onrender.com/subpath', true), null);
  assert.equal(validateBackendOrigin('https://repomind-api.onrender.com?x=1', true), null);
  // Local dev allows loopback HTTP
  assert.ok(validateBackendOrigin('http://127.0.0.1:8000', false));
});

test('rejects path traversal, encoding smuggling, and missing path', () => {
  assert.equal(extractAndValidatePath(new URL('https://app.vercel.app/api/proxy')).path, null);
  for (const bad of [
    '/api/../admin',
    '/api/%2e%2e/secret',
    '/api//health',
    '/api/health@evil.com',
    '/api/foo\\bar',
    '/not-api/health',
    '/api/health?foo=bar',
  ]) {
    const u = new URL('https://app.vercel.app/api/proxy');
    u.searchParams.set('__repomind_path', bad);
    assert.equal(extractAndValidatePath(u).path, null, `expected rejection for ${bad}`);
  }
});

test('injects API_AUTH_TOKEN server-side, strips client secrets, preserves query & client IP', async () => {
  let capturedUrl = '';
  let capturedHeaders;
  const fakeFetch = async (url, init) => {
    capturedUrl = String(url);
    capturedHeaders = new Headers(init.headers);
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: {
        'content-type': 'application/json',
        'set-cookie': 'internal=should_strip',
      },
    });
  };

  const req = new Request(
    'https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Frepos%2Ffile&repo_url=pallets%2Fflask&path=README.md',
    {
      method: 'GET',
      headers: {
        authorization: 'Bearer spoofed-client-token',
        cookie: 'session=spoofed',
        'x-forwarded-for': '203.0.113.10, 10.0.0.1',
      },
    }
  );

  const res = await handleProxyRequest(req, PROD_ENV, fakeFetch);
  assert.equal(res.status, 200);
  assert.equal(
    capturedUrl,
    'https://repomind-api.onrender.com/api/repos/file?repo_url=pallets%2Fflask&path=README.md'
  );
  assert.equal(capturedHeaders.get('authorization'), `Bearer ${PROD_ENV.API_AUTH_TOKEN}`);
  assert.equal(capturedHeaders.get('cookie'), null);
  assert.equal(capturedHeaders.get('x-forwarded-for'), '203.0.113.10');
  assert.equal(res.headers.get('set-cookie'), null);
  assert.equal(res.headers.get('cache-control'), 'no-store');
  const body = await res.text();
  assert.ok(!body.includes(PROD_ENV.API_AUTH_TOKEN));
});

test('forwards POST body, preserves 429 + Retry-After, and enforces same-origin check', async () => {
  let seenBody = '';
  const fakeFetch = async (_url, init) => {
    seenBody = new TextDecoder().decode(init.body);
    return new Response(JSON.stringify({ detail: 'Rate limit exceeded.' }), {
      status: 429,
      headers: { 'content-type': 'application/json', 'retry-after': '12' },
    });
  };

  // Same-origin POST succeeds in forwarding
  const reqOk = new Request('https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Fchat', {
    method: 'POST',
    headers: {
      host: 'repomind-neon.vercel.app',
      origin: 'https://repomind-neon.vercel.app',
      'content-type': 'application/json',
    },
    body: JSON.stringify({ repo_url: 'pallets/flask', message: 'Hi' }),
  });
  const res = await handleProxyRequest(reqOk, PROD_ENV, fakeFetch);
  assert.equal(res.status, 429);
  assert.equal(res.headers.get('retry-after'), '12');
  assert.deepEqual(JSON.parse(seenBody), { repo_url: 'pallets/flask', message: 'Hi' });

  // Cross-origin POST denied
  const reqEvil = new Request('https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Fchat', {
    method: 'POST',
    headers: {
      host: 'repomind-neon.vercel.app',
      origin: 'https://attacker.invalid',
      'content-type': 'application/json',
    },
    body: '{}',
  });
  const resEvil = await handleProxyRequest(reqEvil, PROD_ENV, fakeFetch);
  assert.equal(resEvil.status, 403);
});

test('enforces route allowlist, HTTP method allowlist, and fails closed without secrets', async () => {
  const reqUnknown = new Request('https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Fsecret', {
    method: 'GET',
  });
  assert.equal((await handleProxyRequest(reqUnknown, PROD_ENV)).status, 404);

  const reqBadMethod = new Request('https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Fhealth', {
    method: 'POST',
  });
  assert.equal((await handleProxyRequest(reqBadMethod, PROD_ENV)).status, 405);

  const reqHealth = new Request('https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Fhealth', {
    method: 'GET',
  });
  // Missing API_AUTH_TOKEN in production fails closed (503)
  const rNoToken = await handleProxyRequest(reqHealth, {
    VERCEL_ENV: 'production',
    BACKEND_API_URL: 'https://repomind-api.onrender.com',
  });
  assert.equal(rNoToken.status, 503);

  // Missing BACKEND_API_URL fails closed (503)
  const rNoUrl = await handleProxyRequest(reqHealth, {
    VERCEL_ENV: 'production',
    API_AUTH_TOKEN: 'tok',
  });
  assert.equal(rNoUrl.status, 503);
});

test('protects privileged admin endpoints by default and allows with ADMIN_ACCESS_TOKEN', async () => {
  const fakeFetch = async () => new Response(JSON.stringify({ ok: true }), { status: 200 });

  for (const adminPath of ADMIN_ROUTES) {
    const req = new Request(
      `https://repomind-neon.vercel.app/api/proxy?__repomind_path=${encodeURIComponent(adminPath)}`,
      { method: 'POST', headers: { host: 'repomind-neon.vercel.app', origin: 'https://repomind-neon.vercel.app' }, body: '{}' }
    );
    // Blocked by default in public production
    const blocked = await handleProxyRequest(req.clone(), PROD_ENV, fakeFetch);
    assert.equal(blocked.status, 403, `expected 403 for ${adminPath}`);

    // Blocked if wrong X-Admin-Token
    const envWithAdmin = { ...PROD_ENV, ADMIN_ACCESS_TOKEN: 'admin_secret_123' };
    const reqWrong = new Request(req.url, {
      method: 'POST',
      headers: {
        host: 'repomind-neon.vercel.app',
        origin: 'https://repomind-neon.vercel.app',
        'x-admin-token': 'wrong',
      },
      body: '{}',
    });
    assert.equal((await handleProxyRequest(reqWrong, envWithAdmin, fakeFetch)).status, 403);

    // Allowed with exact X-Admin-Token (and header stripped before forwarding!)
    let leakedAdmin = false;
    const checkFetch = async (_u, init) => {
      leakedAdmin = new Headers(init.headers).has('x-admin-token');
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    };
    const reqOk = new Request(req.url, {
      method: 'POST',
      headers: {
        host: 'repomind-neon.vercel.app',
        origin: 'https://repomind-neon.vercel.app',
        'x-admin-token': 'admin_secret_123',
      },
      body: '{}',
    });
    const okRes = await handleProxyRequest(reqOk, envWithAdmin, checkFetch);
    assert.equal(okRes.status, 200);
    assert.equal(leakedAdmin, false);
  }
});

test('handles body size limit (413), upstream redirect (502), timeout (504), and scrubs errors', async () => {
  const bigBody = 'x'.repeat(1_048_577);
  const reqBig = new Request('https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Fchat', {
    method: 'POST',
    headers: { host: 'repomind-neon.vercel.app', origin: 'https://repomind-neon.vercel.app' },
    body: bigBody,
  });
  assert.equal((await handleProxyRequest(reqBig, PROD_ENV)).status, 413);

  const reqHealth = new Request('https://repomind-neon.vercel.app/api/proxy?__repomind_path=%2Fapi%2Fhealth');
  const redirRes = await handleProxyRequest(
    reqHealth,
    PROD_ENV,
    async () => new Response(null, { status: 302, headers: { location: 'https://evil.invalid' } })
  );
  assert.equal(redirRes.status, 502);

  const errRes = await handleProxyRequest(reqHealth, PROD_ENV, async () => {
    throw new Error(`connect failed with Bearer ${PROD_ENV.API_AUTH_TOKEN}`);
  });
  assert.equal(errRes.status, 502);
  const errText = await errRes.text();
  assert.ok(!errText.includes(PROD_ENV.API_AUTH_TOKEN));

  const timeoutRes = await handleProxyRequest(
    reqHealth,
    { ...PROD_ENV, PROXY_TIMEOUT_MS: '1000' },
    async () => {
      const e = new Error('aborted');
      e.name = 'AbortError';
      throw e;
    }
  );
  assert.equal(timeoutRes.status, 504);
});
