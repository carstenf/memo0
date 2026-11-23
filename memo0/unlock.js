// memo0 passkey (WebAuthn PRF, Safari): the authenticator's PRF output goes to the server, which derives the key
// that unwraps the vault password. A wrong passkey fails the AES-GCM tag, so no signature check is needed.
const b64 = (b) => btoa(String.fromCharCode(...new Uint8Array(b)));
const unb64 = (s) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
const rnd = () => crypto.getRandomValues(new Uint8Array(32));
const say = (t) => { document.getElementById('pkmsg').textContent = t; };
const P = new URL(document.currentScript.src).pathname.replace(/\/unlock\.js$/, '');  // path prefix (public_url)
const info = () => fetch(P + '/passkey').then((r) => r.json());

async function post(url, body) {
  const r = await fetch(P + url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) });
  return r.json();
}

// One assertion with the PRF extension; returns the credential id and the PRF output (both base64).
async function prf(salt, ids) {
  const cred = await navigator.credentials.get({ publicKey: {
    challenge: rnd(), userVerification: 'required',
    allowCredentials: ids.map((id) => ({ type: 'public-key', id: unb64(id) })),
    extensions: { prf: { eval: { first: unb64(salt) } } } } });
  const out = cred.getClientExtensionResults().prf?.results?.first;
  if (!out) throw new Error('this passkey gives no PRF output');
  return { cred: b64(cred.rawId), prf: b64(out) };
}

function on(id, fn) {
  document.getElementById(id)?.addEventListener('click', () => fn().catch((e) => say(String(e.message || e))));
}

on('pkunlock', async () => {
  const i = await info();
  const r = await post('/passkey/unlock', await prf(i.salt, i.creds));
  if (r.ok) location.reload(); else say(r.error);
});

on('pkreg', async () => {
  const i = await info();
  const name = document.title;
  const c = await navigator.credentials.create({ publicKey: {
    challenge: rnd(), rp: { name }, user: { id: rnd(), name, displayName: name },
    pubKeyCredParams: [{ type: 'public-key', alg: -7 }, { type: 'public-key', alg: -257 }],
    authenticatorSelection: { residentKey: 'required', userVerification: 'required' },
    extensions: { prf: {} } } });
  const p = await prf(i.salt, [b64(c.rawId)]);
  const r = await post('/passkey/register', { ...p, passphrase: document.getElementById('pkpass').value });
  say(r.ok ? 'Passkey registered.' : r.error);
});
