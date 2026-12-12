// Page de désinscription toujours en ligne (Cloudflare Worker + KV).
//
// - Vérifie les MÊMES liens signés que l'application (HMAC-SHA256 tronqué à 18 octets, SECRET_DESINSCRIPTION).
// - GET  /desinscription?t=…  : page avec un bouton « Me désinscrire » (un GET ne désinscrit jamais : les antivirus
//                               de messagerie ouvrent les liens).
// - POST /desinscription?t=…  : enregistre la désinscription (bouton, ou « un clic » RFC 8058 de Gmail / Yahoo).
// - GET  /api/desinscrits     : liste pour l'application (Authorization: Bearer JETON_SYNCHRO). L'application la
//                               récupère toutes les 5 minutes et AVANT chaque envoi ; sans synchronisation récente,
//                               elle n'envoie rien.
// Seules les adresses désinscrites sont stockées (obligatoire pour respecter l'opposition), rien d'autre.

const ENTETES_PAGE = {
  'Content-Type': 'text/html; charset=utf-8',
  'Cache-Control': 'no-store',
  'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
  'X-Robots-Tag': 'noindex',
};

const enc = new TextEncoder();
const dec = new TextDecoder();

function deB64url(s) {
  const b = atob(s.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (s.length % 4)) % 4));
  return Uint8Array.from(b, (c) => c.charCodeAt(0));
}

function egalTempsConstant(a, b) {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i];
  return d === 0;
}

// Renvoie l'email si le jeton est authentique, sinon null (même format que moteur/desinscription.py)
export async function lireJeton(secret, valeur) {
  try {
    if (!secret || !valeur) return null;
    const [partie, sig] = valeur.split('.', 2);
    if (!partie || !sig) return null;
    const charge = deB64url(partie);
    const cle = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    const attendu = new Uint8Array(await crypto.subtle.sign('HMAC', cle, charge)).slice(0, 18);
    if (!egalTempsConstant(attendu, deB64url(sig))) return null;
    const texte = dec.decode(charge);
    const i = texte.indexOf(':');
    if (i < 1) return null;
    const email = texte.slice(i + 1).trim().toLowerCase();
    return email.includes('@') ? email : null;
  } catch {
    return null;
  }
}

const echapper = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function page(env, statut, titre, contenu) {
  const pied = env.RAISON_SOCIALE ? `<p class="pied">${echapper(env.RAISON_SOCIALE)}</p>` : '';
  const html = `<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>${echapper(titre)}</title>
<style>
body{margin:0;background:#f4f4f2;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1f1f1f}
main{max-width:480px;margin:12vh auto;background:#fff;border-radius:10px;padding:32px 28px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
h1{font-size:22px;margin:0 0 12px} p{line-height:1.55;margin:0 0 16px}
button{background:#C2451F;color:#fff;border:0;border-radius:6px;padding:12px 22px;font-size:16px;font-weight:600;cursor:pointer}
.pied{color:#6b6b6b;font-size:13px;margin:24px 0 0}
</style></head><body><main><h1>${echapper(titre)}</h1>${contenu}${pied}</main></body></html>`;
  return new Response(html, { status: statut, headers: ENTETES_PAGE });
}

const LIEN_INVALIDE = '<p>Ce lien de désinscription est incomplet ou abîmé. Répondez simplement « STOP » à notre email : nous vous retirerons de notre liste.</p>';

async function desinscrire(env, email, source) {
  const cle = `email:${email}`;
  if (await env.DESINSCRITS.get(cle) !== null) return;
  const quand = new Date().toISOString().replace(/\.\d{3}Z$/, '+00:00');
  // Les infos sont aussi en métadonnées : la liste se lit sans une lecture par adresse
  await env.DESINSCRITS.put(cle, '1', { metadata: { quand, source } });
}

async function liste(env) {
  const out = [];
  let cursor;
  do {
    const r = await env.DESINSCRITS.list({ prefix: 'email:', cursor });
    for (const k of r.keys) out.push({ email: k.name.slice(6), quand: k.metadata?.quand || '', source: k.metadata?.source || '' });
    cursor = r.list_complete ? undefined : r.cursor;
  } while (cursor);
  return out;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === '/sante') return new Response('OK', { headers: { 'Cache-Control': 'no-store' } });

    if (url.pathname === '/api/desinscrits') {
      if (request.method !== 'GET') return new Response('Méthode non autorisée', { status: 405 });
      const fourni = enc.encode((request.headers.get('Authorization') || '').replace(/^Bearer\s+/i, ''));
      const attendu = enc.encode(env.JETON_SYNCHRO || '');
      if (!env.JETON_SYNCHRO || env.JETON_SYNCHRO.length < 32 || !egalTempsConstant(fourni, attendu)) {
        return Response.json({ erreur: 'Jeton refusé' }, { status: 401 });
      }
      return Response.json({ desinscrits: await liste(env) }, { headers: { 'Cache-Control': 'no-store' } });
    }

    if (url.pathname !== '/desinscription') return page(env, 404, 'Page introuvable', '');

    if (request.method === 'GET') {
      const t = url.searchParams.get('t') || '';
      const email = await lireJeton(env.SECRET_DESINSCRIPTION, t);
      if (!email) return page(env, 400, 'Lien invalide', LIEN_INVALIDE);
      if (await env.DESINSCRITS.get(`email:${email}`) !== null) {
        return page(env, 200, 'Vous êtes déjà désinscrit', `<p>L'adresse <strong>${echapper(email)}</strong> ne recevra plus aucun message de notre part.</p>`);
      }
      return page(env, 200, 'Ne plus recevoir nos messages',
        `<p>Confirmez que l'adresse <strong>${echapper(email)}</strong> ne doit plus recevoir aucun email de notre part.</p>` +
        `<form method="post" action="/desinscription?t=${echapper(encodeURIComponent(t))}"><button type="submit">Me désinscrire</button></form>`);
    }

    if (request.method === 'POST') {
      const corps = (await request.text()).slice(0, 10000);
      const donnees = new URLSearchParams(corps);
      const t = url.searchParams.get('t') || donnees.get('t') || '';
      const unClic = donnees.has('List-Unsubscribe');   // RFC 8058 : « Se désabonner » de Gmail / Yahoo
      const email = await lireJeton(env.SECRET_DESINSCRIPTION, t);
      if (!email) return page(env, 400, 'Lien invalide', LIEN_INVALIDE);
      await desinscrire(env, email, unClic ? 'un clic (client mail)' : 'lien dans l\'email');
      return page(env, 200, "C'est fait",
        `<p>L'adresse <strong>${echapper(email)}</strong> ne recevra plus aucun message de notre part. Toutes nos excuses pour le dérangement.</p>`);
    }

    return new Response('Méthode non autorisée', { status: 405 });
  },
};
