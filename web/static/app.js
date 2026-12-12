'use strict';

// ------------------------------------------------------------------ outils
const JETON = document.querySelector('meta[name=jeton]').content;
const vue = document.getElementById('vue');
let minuterie = null;

async function api(chemin, corps) {
  const opts = { headers: { 'X-Jeton': JETON } };
  if (corps !== undefined) {
    opts.method = 'POST';
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(corps);
  }
  const rep = await fetch(chemin, opts);
  const data = await rep.json().catch(() => ({}));
  if (!rep.ok) throw new Error(data.erreur || `Erreur ${rep.status}`);
  return data;
}

function h(tag, attrs, ...enfants) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v === null || v === undefined) continue;
    if (k === 'class') el.className = v;
    else if (k === 'value') el.value = v;
    else if (k === 'checked') el.checked = !!v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const e of enfants.flat(Infinity)) {
    if (e === null || e === undefined || e === false) continue;
    el.append(e instanceof Node ? e : String(e));
  }
  return el;
}

function notifier(message, type = '') {
  const n = h('div', { class: 'notif ' + type }, message);
  document.getElementById('notifications').append(n);
  setTimeout(() => n.remove(), type === 'erreur' ? 9000 : 4000);
}

async function action(bouton, fn) {
  const avant = bouton && bouton.textContent;
  if (bouton) { bouton.disabled = true; bouton.textContent = 'Patientez…'; }
  try { return await fn(); }
  catch (e) { notifier(e.message, 'erreur'); return undefined; }
  finally { if (bouton) { bouton.disabled = false; bouton.textContent = avant; } }
}

const dateFr = (iso) => iso ? new Date(iso).toLocaleString('fr-FR', { weekday: 'short', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—';
const heureFr = (iso) => iso ? new Date(iso).toLocaleString('fr-FR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '—';

const STATUTS_CAMPAGNE = {
  brouillon: ['Brouillon', ''], programmee: ['Programmée', 'bleu'], en_cours: ['En cours', 'vert'],
  en_pause: ['En pause', 'orange'], interrompue: ['Interrompue', 'orange'], arretee: ['Arrêtée', 'rouge'],
  terminee: ['Terminée', 'vert'], annulee: ['Annulée', ''],
};
const STATUTS_ENVOI = {
  envoye: ['Envoyé', 'vert'], echoue: ['Échoué', 'rouge'], en_attente: ['En attente', 'orange'],
  en_cours: ['En cours', 'bleu'], incertain: ['Incertain', 'orange'],
};
const badge = (table, cle) => { const [t, c] = table[cle] || [cle, '']; return h('span', { class: 'badge ' + c }, t); };

function bandeauProblemes(liste, titre) {
  return h('div', { class: 'bandeau erreur' }, h('strong', {}, titre), h('ul', {}, liste.map((p) => h('li', {}, p))));
}

// ------------------------------------------------------------- navigation
const VUES = {
  tableau: vueTableau, prospects: vueProspects, campagnes: vueCampagnes, campagne: vueCampagne,
  journal: vueJournal, suppression: vueSuppression, configuration: vueConfiguration,
  prospection: vueProspection, validation: vueValidation, suivi: vueSuivi,
};

async function router() {
  clearInterval(minuterie);
  const [nom, param] = (location.hash.slice(1) || 'tableau').split('/');
  document.querySelectorAll('#nav a').forEach((a) => {
    const cible = a.getAttribute('href').slice(1);
    a.classList.toggle('actif', cible === nom || (nom === 'campagne' && cible === 'campagnes'));
  });
  const fn = VUES[nom] || vueTableau;
  try { await fn(param); }
  catch (e) { vue.replaceChildren(h('div', { class: 'bandeau erreur' }, e.message)); }
}
window.addEventListener('hashchange', router);

// ----------------------------------------------------------- tableau de bord
async function vueTableau() {
  const dessiner = async () => {
    const e = await api('/api/etat');
    const k = e.compteurs;
    const actives = e.campagnes.filter((c) => ['en_cours', 'programmee'].includes(c.statut));
    const interrompues = e.campagnes.filter((c) => ['interrompue', 'arretee'].includes(c.statut));
    const enfants = [
      h('div', { class: 'entete' }, h('div', {},
        h('h1', {}, 'Tableau de bord'),
        h('p', { class: 'sous-titre' }, e.fenetre_ouverte
          ? `Plage d'envoi ouverte (${e.config.heure_debut} h – ${e.config.heure_fin} h).`
          : `Plage d'envoi fermée. Prochaine ouverture : ${dateFr(e.prochaine_ouverture)}.`)),
        h('a', { class: 'bouton', href: '#campagne/nouvelle' }, '+ Nouvelle campagne')),
    ];
    if (interrompues.length) {
      enfants.push(h('div', { class: 'bandeau alerte' }, h('strong', {}, 'À regarder : '),
        interrompues.map((c) => h('div', {}, h('a', { href: '#campagne/' + c.id }, c.nom), ` — ${STATUTS_CAMPAGNE[c.statut][0]} : ${c.motif}`))));
    }
    if (k.incertains) {
      enfants.push(h('div', { class: 'bandeau alerte' }, `${k.incertains} envoi(s) « incertain(s) » : l'application s'est arrêtée pendant l'envoi. `,
        'Ils ne seront jamais renvoyés automatiquement (pour éviter un doublon).'));
    }
    const pct = Math.min(100, Math.round(100 * e.quota.utilises / Math.max(1, e.quota.total)));
    enfants.push(h('div', { class: 'grille' },
      h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, `${e.quota.utilises} / ${e.quota.total}`),
        h('div', { class: 'libelle' }, "Envois aujourd'hui (quota)"), h('div', { class: 'barre-progression' }, h('div', { style: `width:${pct}%` }))),
      h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, actives.length), h('div', { class: 'libelle' }, 'Campagnes actives ou programmées')),
      h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, k.envoyes), h('div', { class: 'libelle' }, 'Emails réels envoyés')),
      h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, `${k.avec_email} / ${k.prospects}`), h('div', { class: 'libelle' }, 'Prospects avec email')),
      h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, k.repondu), h('div', { class: 'libelle' }, 'Ont répondu')),
      h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, k.suppression), h('div', { class: 'libelle' }, 'Liste de suppression')),
    ));
    enfants.push(h('div', { class: 'deux' },
      h('div', { class: 'carte' }, h('h2', {}, 'Campagnes'),
        e.campagnes.length ? tableauCampagnes(e.campagnes.slice(0, 6)) : h('p', { class: 'vide' }, 'Aucune campagne pour le moment.')),
      h('div', { class: 'carte' }, h('h2', {}, 'Activité récente'),
        e.evenements.length ? h('ul', { class: 'fil' }, e.evenements.map((ev) => h('li', {},
          h('span', { class: 'quand' }, heureFr(ev.quand)),
          h('span', {}, ev.niveau !== 'info' ? h('span', { class: 'badge ' + ({ succes: 'vert', alerte: 'orange', erreur: 'rouge' }[ev.niveau] || '') },
            ({ succes: 'OK', alerte: 'Alerte', erreur: 'Erreur' }[ev.niveau] || ev.niveau)) : null, ' ',
          ev.campagne ? h('strong', {}, ev.campagne + ' · ') : null, ev.message)))) : h('p', { class: 'vide' }, 'Rien pour le moment.'))));
    vue.replaceChildren(...enfants);
  };
  await dessiner();
  minuterie = setInterval(() => dessiner().catch(() => {}), 15000);
}

function tableauCampagnes(liste) {
  return h('div', { class: 'tableau' }, h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'Campagne'), h('th', {}, 'Statut'), h('th', {}, 'Départ'), h('th', {}, 'Initiaux'), h('th', {}, 'Relances'), h('th', {}, 'Réponses'))),
    h('tbody', {}, liste.map((c) => h('tr', {},
      h('td', {}, h('a', { href: '#campagne/' + c.id }, c.nom), c.motif && c.statut !== 'brouillon' ? h('div', { class: 'aide' }, c.motif) : null),
      h('td', {}, badge(STATUTS_CAMPAGNE, c.statut)),
      h('td', {}, dateFr(c.envoi_prevu_le)),
      h('td', { class: 'num' }, `${c.stats.initial.envoye || 0}${c.stats.cibles ? ' / ' + c.stats.cibles : ''}`),
      h('td', { class: 'num' }, c.stats.relance.envoye || 0),
      h('td', { class: 'num' }, c.stats.reponses))))));
}

// ---------------------------------------------------------------- prospects
async function vueProspects() {
  const { prospects } = await api('/api/prospects');
  const recherche = h('input', { type: 'search', placeholder: 'Rechercher une entreprise, une ville, un email…' });
  const corps = h('tbody');
  const fichier = h('input', { type: 'file', accept: '.csv,text/csv' });
  const rapport = h('div');

  const enregistrer = async (p, champ, input) => {
    if ((p[champ] || '') === input.value.trim()) return;
    try {
      const r = await api('/api/prospects/' + p.id, { [champ]: input.value });
      Object.assign(p, r.prospect);
      input.value = p[champ];
      notifier('Enregistré', 'ok');
      dessiner();
    } catch (e) { notifier(e.message, 'erreur'); input.value = p[champ] || ''; }
  };
  const champ = (p, nom, type = 'text', placeholder = '') =>
    h('input', { type, value: p[nom] || '', placeholder, onchange: (ev) => enregistrer(p, nom, ev.target) });

  const statut = (p) => {
    if (p.supprime) return h('span', { class: 'badge rouge', title: p.supprime }, 'Désinscrit');
    if (p.statut === 'repondu') return h('span', { class: 'badge bleu' }, 'A répondu');
    if (p.statut === 'invalide') return h('span', { class: 'badge rouge', title: p.note_statut }, 'Adresse en erreur');
    if (!p.email) return h('span', { class: 'badge' }, 'Sans email');
    return h('span', { class: 'badge vert' }, 'Contactable');
  };

  function dessiner() {
    const q = recherche.value.toLowerCase();
    const liste = prospects.filter((p) => !q || [p.entreprise, p.ville, p.email, p.metier, p.prenom].join(' ').toLowerCase().includes(q));
    corps.replaceChildren(...liste.map((p) => h('tr', {},
      h('td', {}, h('strong', {}, p.entreprise), h('div', { class: 'aide' }, [p.metier, p.ville].filter(Boolean).join(' · ')),
        p.site ? h('div', { class: 'aide tronque' }, h('a', { href: p.site, target: '_blank', rel: 'noopener' }, p.site.replace(/^https?:\/\//, ''))) : null),
      h('td', {}, champ(p, 'prenom', 'text', 'Prénom')),
      h('td', {}, champ(p, 'email', 'email', 'email@entreprise.fr')),
      h('td', {}, champ(p, 'message_perso', 'text', 'Phrase personnalisée (facultatif)')),
      h('td', {}, statut(p)),
      h('td', {}, h('div', { class: 'actions' },
        p.statut === 'repondu'
          ? h('button', { class: 'discret', onclick: () => changerStatut(p, 'actif') }, 'Annuler « répondu »')
          : h('button', { class: 'discret', title: 'Plus aucune relance', onclick: () => changerStatut(p, 'repondu') }, 'A répondu'),
        p.email && !p.supprime ? h('button', { class: 'discret', onclick: () => desinscrire(p) }, 'Désinscrire') : null)))));
  }
  async function changerStatut(p, s) {
    try { await api(`/api/prospects/${p.id}/statut`, { statut: s }); p.statut = s; dessiner(); } catch (e) { notifier(e.message, 'erreur'); }
  }
  async function desinscrire(p) {
    if (!confirm(`Ajouter ${p.email} à la liste de suppression ? Cette adresse ne recevra plus jamais d'email.`)) return;
    try { await api('/api/suppression', { email: p.email, source: 'interface (prospects)' }); p.supprime = 'manuel'; dessiner(); } catch (e) { notifier(e.message, 'erreur'); }
  }
  recherche.addEventListener('input', dessiner);

  const boutonImport = h('button', { class: 'principal', onclick: (ev) => action(ev.target, async () => {
    const f = fichier.files[0];
    if (!f) throw new Error('Choisissez un fichier CSV.');
    const r = await api('/api/prospects/import', { csv: await f.text() });
    const lignes = [...r.ignores, ...r.emails_invalides.map((x) => 'Email invalide ignoré — ' + x), ...r.doublons.map((x) => 'Doublon — ' + x)];
    rapport.replaceChildren(h('div', { class: 'bandeau ' + (lignes.length ? 'alerte' : 'ok') },
      h('strong', {}, `${r.crees} prospect(s) ajouté(s), ${r.maj} complété(s), ${r.inchanges} inchangé(s).`), lignes.length ? h('ul', {}, lignes.map((l) => h('li', {}, l))) : null));
    const nouveau = await api('/api/prospects');
    prospects.splice(0, prospects.length, ...nouveau.prospects);
    dessiner();
  }) }, 'Importer');

  const avecEmail = prospects.filter((p) => p.email).length;
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Prospects'),
      h('p', { class: 'sous-titre' }, `${prospects.length} prospects, dont ${avecEmail} avec une adresse email. Les modifications sont enregistrées dès que vous quittez le champ.`))),
    h('div', { class: 'carte' }, h('h2', {}, 'Importer un fichier CSV'),
      h('p', { class: 'aide' }, "L'export de Prospecteur (", h('code', {}, 'exports/liste-appels-….csv'), ') est accepté tel quel. ',
        'Ajoutez-y une colonne ', h('code', {}, 'Email'), ' et éventuellement ', h('code', {}, 'Prénom'), ', ou saisissez-les ci-dessous. ',
        'Réimporter ne crée pas de doublon et n\'efface jamais une saisie manuelle. Les prospects au statut « Refus » ne sont pas importés.'),
      h('div', { class: 'actions' }, fichier, boutonImport), rapport),
    h('div', { class: 'carte' }, recherche, h('div', { class: 'tableau' }, h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Entreprise'), h('th', {}, 'Prénom'), h('th', {}, 'Email'), h('th', {}, 'Message personnalisé'), h('th', {}, 'Statut'), h('th', {}))),
      corps)), prospects.length ? null : h('p', { class: 'vide' }, 'Aucun prospect : importez un CSV.')),
  );
  dessiner();
}

// ---------------------------------------------------------------- campagnes
async function vueCampagnes() {
  const e = await api('/api/etat');
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Campagnes'),
      h('p', { class: 'sous-titre' }, 'Séquence de 2 emails maximum par prospect : premier contact, puis une relance seulement sans réponse.')),
      h('a', { class: 'bouton', href: '#campagne/nouvelle' }, '+ Nouvelle campagne')),
    h('div', { class: 'carte' }, e.campagnes.length ? tableauCampagnes(e.campagnes) : h('p', { class: 'vide' }, 'Aucune campagne.')),
  );
}

async function vueCampagne(param) {
  const meta = await api('/api/campagnes/modele');
  const id = param && param !== 'nouvelle' ? Number(param) : null;
  const d = id ? await api('/api/campagnes/' + id) : null;
  const c = d ? d.campagne : JSON.parse(JSON.stringify(meta.modele));
  const editable = !d || c.statut === 'brouillon';
  const enfants = [];

  enfants.push(h('div', { class: 'entete' },
    h('div', {}, h('a', { href: '#campagnes', class: 'aide' }, '← Campagnes'),
      h('h1', {}, id ? c.nom : 'Nouvelle campagne', ' ', id ? badge(STATUTS_CAMPAGNE, c.statut) : null),
      c.motif && id && c.statut !== 'brouillon' ? h('p', { class: 'sous-titre' }, c.motif) : null),
    d ? actionsCampagne(d) : null));

  if (d && !editable) enfants.push(suiviCampagne(d));
  enfants.push(formulaireCampagne(c, meta, id, editable));
  if (d) {
    enfants.push(sectionVerifier(d));
    if (c.statut === 'brouillon') enfants.push(sectionProgrammer(d));
    enfants.push(sectionCibles(d));
    if (d.envois.length) enfants.push(sectionEnvois(d));
  }
  vue.replaceChildren(...enfants);
  if (d && ['en_cours', 'programmee'].includes(c.statut)) {
    minuterie = setInterval(async () => {
      try {
        const n = await api('/api/campagnes/' + id);
        if (n.campagne.statut !== c.statut || JSON.stringify(n.stats) !== JSON.stringify(d.stats)) router();
      } catch (e) { /* ignore */ }
    }, 15000);
  }
}

function actionsCampagne(d) {
  const c = d.campagne;
  const demanderNom = (texte) => prompt(`${texte}\n\nTapez le nom exact de la campagne pour confirmer :\n${c.nom}`);
  const faire = (act, corps = {}) => async (ev) => {
    const r = await action(ev.target, () => api(`/api/campagnes/${c.id}/${act}`, corps));
    if (r) { notifier('Fait', 'ok'); router(); }
  };
  const btns = [];
  if (['en_cours', 'programmee'].includes(c.statut)) btns.push(h('button', { onclick: faire('pause') }, 'Mettre en pause'));
  if (['en_pause', 'interrompue', 'arretee'].includes(c.statut)) {
    btns.push(h('button', { class: 'principal', onclick: async (ev) => {
      const nom = demanderNom('Reprendre les envois RÉELS de cette campagne ?');
      if (nom !== null) await faire('reprendre', { confirmation: nom })(ev);
    } }, 'Reprendre'));
  }
  if (!['terminee', 'annulee', 'brouillon'].includes(c.statut)) {
    btns.push(h('button', { class: 'discret', onclick: async (ev) => {
      if (confirm('Annuler définitivement la campagne ? Plus aucun email ne partira.')) await faire('annuler')(ev);
    } }, 'Annuler la campagne'));
  }
  if (c.statut === 'brouillon') {
    btns.push(h('button', { class: 'discret', onclick: async (ev) => {
      if (!confirm('Supprimer ce brouillon ?')) return;
      const r = await action(ev.target, () => api(`/api/campagnes/${c.id}/supprimer`, {}));
      if (r) location.hash = '#campagnes';
    } }, 'Supprimer'));
  }
  return h('div', { class: 'actions' }, btns);
}

function suiviCampagne(d) {
  const s = d.stats;
  const n = (o, k) => o[k] || 0;
  const reste = d.reste || {};
  return h('div', { class: 'grille' },
    h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, `${n(s.initial, 'envoye')} / ${s.cibles}`), h('div', { class: 'libelle' }, 'Premiers emails envoyés')),
    h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, n(s.relance, 'envoye')), h('div', { class: 'libelle' }, 'Relances envoyées')),
    h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, s.reponses), h('div', { class: 'libelle' }, 'Réponses / STOP')),
    h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, n(s.initial, 'echoue') + n(s.relance, 'echoue')), h('div', { class: 'libelle' }, 'Échecs définitifs')),
    h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, n(s.initial, 'en_attente') + n(s.relance, 'en_attente')), h('div', { class: 'libelle' }, 'En attente de nouvel essai')),
    h('div', { class: 'chiffre' }, h('div', { class: 'valeur' }, (reste.initiaux || 0) + (reste.relances || 0)), h('div', { class: 'libelle' }, 'Restant à envoyer (relances comprises)')),
  );
}

function formulaireCampagne(c, meta, id, editable) {
  const ro = !editable;
  const nom = h('input', { type: 'text', value: c.nom, disabled: ro, placeholder: 'ex. Plombiers Voironnais — décembre' });
  const objet1 = h('input', { type: 'text', value: c.objet1, disabled: ro });
  const corps1 = h('textarea', { disabled: ro }); corps1.value = c.corps1;
  const objet2 = h('input', { type: 'text', value: c.objet2, disabled: ro });
  const corps2 = h('textarea', { disabled: ro }); corps2.value = c.corps2;
  const msgDefaut = h('input', { type: 'text', value: c.message_defaut, disabled: ro });
  const delai = h('input', { type: 'number', min: 1, max: 30, value: c.delai_relance_jours, disabled: ro });
  const filtre = c.filtre || { metiers: [], villes: [], recherches: [] };
  const puces = (liste, choisis, libelle = (v) => v, valeur = (v) => v) => h('div', { class: 'puces' }, liste.length ? liste.map((v) =>
    h('label', {}, h('input', { type: 'checkbox', value: valeur(v), checked: choisis.includes(valeur(v)), disabled: ro }), libelle(v))) : h('span', { class: 'aide' }, '—'));
  const metiers = puces(meta.metiers, filtre.metiers || []);
  const villes = puces(meta.villes, filtre.villes || []);
  const recherches = puces(meta.recherches || [], (filtre.recherches || []).map(String), (r) => r.libelle, (r) => String(r.id));
  const coches = (bloc) => [...bloc.querySelectorAll('input:checked')].map((i) => i.value);
  const contenu = h('select', { disabled: ro },
    h('option', { value: 'modele' }, 'Modèle commun (mêmes textes pour tous, avec variables)'),
    h('option', { value: 'ia' }, 'Emails IA validés (un email unique par entreprise)'));
  contenu.value = c.contenu || 'modele';
  const blocModele = h('div');
  const blocIa = h('div', { class: 'bandeau' }, "Chaque prospect reçoit l'email généré pour lui et validé dans la page « Validation ». ",
    'Seuls les prospects dont l\'email est validé sont envoyés ; les autres apparaissent dans « Exclus ». ',
    'Mentions légales et désinscription restent ajoutées automatiquement.');
  const basculer = () => { blocModele.hidden = contenu.value === 'ia'; blocIa.hidden = contenu.value !== 'ia'; };
  contenu.addEventListener('change', basculer);

  const enregistrer = h('button', { class: 'principal', onclick: (ev) => action(ev.target, async () => {
    const corps = { nom: nom.value, objet1: objet1.value, corps1: corps1.value, objet2: objet2.value, corps2: corps2.value,
      message_defaut: msgDefaut.value, delai_relance_jours: Number(delai.value), contenu: contenu.value,
      filtre: { metiers: coches(metiers), villes: coches(villes), recherches: coches(recherches).map(Number) } };
    const r = await api(id ? '/api/campagnes/' + id : '/api/campagnes', corps);
    notifier('Campagne enregistrée', 'ok');
    if (!id) location.hash = '#campagne/' + r.id; else router();
  }) }, id ? 'Enregistrer' : 'Créer la campagne');

  return h('div', { class: 'carte' },
    h('h2', {}, editable ? '1. Contenu et cible' : 'Contenu'),
    editable ? h('p', { class: 'aide' }, 'Variables : ', ['salutation', 'prenom', 'entreprise', 'ville', 'metier', 'message_perso', 'lien_landing', 'expediteur']
      .map((v) => h('code', {}, `{{${v}}}`)).reduce((a, b) => [a, ' ', b]),
      '. « salutation » donne « Bonjour Paul, » ou « Bonjour, » sans prénom. Un paragraphe qui ne contient que {{lien_landing}} devient un bouton. ',
      'Les mentions légales et le lien de désinscription sont ajoutés automatiquement en bas de chaque email.') : null,
    h('label', {}, 'Nom de la campagne'), nom,
    h('label', {}, 'Contenu des emails'), contenu, blocIa,
    (blocModele.append(
      h('div', { class: 'deux' },
        h('div', {}, h('h3', {}, 'Email 1 · premier contact'), h('label', {}, 'Objet'), objet1, h('label', {}, 'Texte'), corps1),
        h('div', {}, h('h3', {}, 'Email 2 · relance ', h('span', { class: 'aide' }, '(laisser vide = pas de relance)')),
          h('label', {}, 'Objet'), objet2, h('label', {}, 'Texte'), corps2)),
      h('label', {}, 'Message personnalisé par défaut ', h('span', { class: 'aide' }, '— utilisé pour {{message_perso}} quand le prospect n\'a pas sa propre phrase')), msgDefaut,
    ), basculer(), blocModele),
    h('label', {}, 'Relancer après (jours sans réponse)'), delai,
    h('label', {}, 'Prospections automatiques ', h('span', { class: 'aide' }, '(aucune cochée = toutes)')), recherches,
    h('label', {}, 'Métiers ciblés ', h('span', { class: 'aide' }, '(aucun coché = tous)')), metiers,
    h('label', {}, 'Villes ciblées ', h('span', { class: 'aide' }, '(aucune cochée = toutes)')), villes,
    editable ? h('div', { class: 'actions', style: 'margin-top:16px' }, enregistrer) : null);
}

function sectionVerifier(d) {
  const c = d.campagne;
  const sortie = h('div');
  const prospectsApercu = [...d.eligibles, ...d.exclus];
  const choix = h('select', {}, prospectsApercu.map((p) => h('option', { value: p.id }, `${p.entreprise}${p.email ? ' — ' + p.email : ''}`)));
  const etape = h('select', {}, h('option', { value: 1 }, 'Email 1'), c.objet2 ? h('option', { value: 2 }, 'Email 2 (relance)') : null);
  const nbTest = h('select', {}, [1, 2, 3].map((n) => h('option', { value: n }, `${n} prospect${n > 1 ? 's' : ''}`)));

  const apercu = async (ev) => {
    const r = await action(ev.target, () => api(`/api/campagnes/${c.id}/apercu`, { prospect_id: Number(choix.value), etape: Number(etape.value) }));
    if (!r) return;
    const cadre = h('iframe', { class: 'apercu', sandbox: '', title: 'Aperçu HTML' });
    cadre.srcdoc = r.html;
    const texte = h('pre', { class: 'texte-brut' }, r.texte);
    texte.hidden = true;
    const bHtml = h('button', { class: 'actif', onclick: () => { cadre.hidden = false; texte.hidden = true; bHtml.classList.add('actif'); bTxt.classList.remove('actif'); } }, 'HTML');
    const bTxt = h('button', { onclick: () => { cadre.hidden = true; texte.hidden = false; bTxt.classList.add('actif'); bHtml.classList.remove('actif'); } }, 'Texte brut');
    sortie.replaceChildren(h('h3', {}, 'Objet : ', r.objet), h('p', { class: 'aide' }, 'Destinataire : ', r.destinataire || '(pas d\'email)'),
      h('div', { class: 'onglets' }, bHtml, bTxt), cadre, texte);
  };

  const simuler = async (ev) => {
    const r = await action(ev.target, () => api(`/api/campagnes/${c.id}/simuler`, {}));
    if (!r) return;
    const s = r.resume;
    sortie.replaceChildren(
      h('div', { class: 'bandeau info' }, h('strong', {}, 'Simulation (dry-run) — aucun email envoyé. '),
        `${s.eligibles} prospect(s) éligible(s) : ${s.initiaux} premier(s) email(s) et ${s.relances} relance(s) prévue(s), `,
        s.debut ? `du ${s.debut} au ${s.fin}, sur ${s.jours_envoi} jour(s). ` : '',
        `Rythme : ${s.intervalle} entre deux emails, ${s.quota_jour} par jour maximum, ${s.fenetre}. `, h('br'), r.note),
      r.exclus.length ? h('div', { class: 'bandeau alerte' }, h('strong', {}, `${r.exclus.length} prospect(s) exclu(s) :`),
        h('ul', {}, r.exclus.map((x) => h('li', {}, `${x.entreprise}${x.email ? ' (' + x.email + ')' : ''} — ${x.raison}`)))) : null,
      r.actions.length ? h('div', { class: 'tableau' }, h('table', {},
        h('thead', {}, h('tr', {}, h('th', {}, 'Quand'), h('th', {}, 'Email'), h('th', {}, 'Destinataire'), h('th', {}, 'Objet'))),
        h('tbody', {}, r.actions.map((a) => h('tr', {},
          h('td', {}, a.quand), h('td', {}, a.etape === 1 ? 'Initial' : h('span', { class: 'badge orange' }, 'Relance')),
          h('td', {}, h('strong', {}, a.entreprise), h('div', { class: 'aide' }, a.email)), h('td', {}, a.objet)))))) : h('p', { class: 'vide' }, 'Aucun envoi prévu.'),
    );
  };

  const tester = async (ev) => {
    if (!confirm('Envoyer des emails de TEST à l\'adresse EMAIL_TEST (jamais aux prospects) ?')) return;
    const r = await action(ev.target, () => api(`/api/campagnes/${c.id}/tester`, { nb: Number(nbTest.value) }));
    if (!r) return;
    const ok = r.resultats.every((x) => x.statut === 'envoye');
    sortie.replaceChildren(h('div', { class: 'bandeau ' + (ok ? 'ok' : 'erreur') },
      h('strong', {}, `Emails de test envoyés à ${r.destinataire} :`),
      h('ul', {}, r.resultats.map((x) => h('li', {}, `${x.etape === 1 ? 'Email 1' : 'Relance'} (${x.entreprise}) — ${STATUTS_ENVOI[x.statut] ? STATUTS_ENVOI[x.statut][0] : x.statut}`,
        x.code && x.statut !== 'envoye' ? ` : ${x.code} ${x.detail || ''}` : ''))),
      ok ? h('p', {}, 'Vérifiez le rendu, les liens et le lien de désinscription dans votre boîte (il désinscrit l\'adresse de test, pas le prospect).') : null));
  };

  return h('div', { class: 'carte' },
    h('h2', {}, '2. Vérifier avant d\'envoyer'),
    h('div', { class: 'actions' }, choix, etape, h('button', { onclick: apercu }, 'Aperçu')),
    h('div', { class: 'actions', style: 'margin-top:10px' },
      h('button', { onclick: simuler }, 'Simuler la campagne (dry-run)'),
      h('span', { class: 'aide' }, 'ou'), nbTest, h('button', { onclick: tester }, 'Envoyer un test à mon adresse')),
    h('div', { style: 'margin-top:16px' }, sortie));
}

function sectionProgrammer(d) {
  const c = d.campagne;
  const dans = new Date(Date.now() + 10 * 60000);
  dans.setSeconds(0, 0);
  const local = new Date(dans.getTime() - dans.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  const quand = h('input', { type: 'datetime-local', value: local });
  const nom = h('input', { type: 'text', placeholder: c.nom, autocomplete: 'off' });
  const caseOk = h('input', { type: 'checkbox' });
  const sortie = h('div');
  const bouton = h('button', { class: 'danger', disabled: true }, 'Programmer l\'envoi réel');
  const maj = () => { bouton.disabled = !(caseOk.checked && nom.value.trim() === c.nom); };
  caseOk.addEventListener('change', maj);
  nom.addEventListener('input', maj);
  bouton.addEventListener('click', (ev) => action(ev.target, async () => {
    try {
      const r = await api(`/api/campagnes/${c.id}/programmer`, { quand: quand.value, confirmation: nom.value });
      notifier(`Envoi réel programmé pour ${r.eligibles} prospect(s)`, 'ok');
      if (r.domaines_sans_mx.length) notifier('Adresses écartées (domaine sans serveur mail) : ' + r.domaines_sans_mx.join(', '));
      router();
    } catch (e) {
      sortie.replaceChildren(h('div', { class: 'bandeau erreur' }, h('pre', {}, e.message)));
      throw e;
    }
  }));
  return h('div', { class: 'carte zone-reelle' },
    h('h2', {}, '3. Envoi réel aux prospects'),
    h('p', {}, `${d.eligibles.length} prospect(s) recevront de vrais emails, un par un, avec une pause aléatoire de 2 à 4 minutes. `,
      'Toutes les vérifications (SMTP, SPF, DKIM, DMARC, mentions, lien de désinscription) sont refaites maintenant puis au moment du départ.'),
    h('label', {}, 'Date et heure de départ'), quand,
    h('label', {}, 'Tapez le nom de la campagne pour confirmer'), nom,
    h('label', { class: 'case' }, caseOk, 'Je confirme vouloir contacter de vrais prospects avec ce message.'),
    h('div', { class: 'actions', style: 'margin-top:12px' }, bouton), sortie);
}

function sectionCibles(d) {
  return h('div', { class: 'carte' },
    h('h2', {}, `Cible : ${d.eligibles.length} éligible(s), ${d.exclus.length} exclu(s)`),
    d.campagne.statut === 'brouillon' ? h('p', { class: 'aide' }, 'La liste sera figée au moment de la programmation. Les exclusions sont revérifiées juste avant chaque email.') : null,
    d.exclus.length ? h('details', {}, h('summary', {}, 'Voir les prospects exclus'),
      h('ul', {}, d.exclus.map((x) => h('li', {}, `${x.entreprise}${x.email ? ' (' + x.email + ')' : ''} — ${x.raison}`)))) : null);
}

function sectionEnvois(d) {
  return h('div', { class: 'carte' }, h('h2', {}, 'Envois'),
    h('div', { class: 'tableau' }, h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Date'), h('th', {}, 'Mode'), h('th', {}, 'Email'), h('th', {}, 'Destinataire'), h('th', {}, 'Statut'), h('th', {}, 'Erreur'))),
      h('tbody', {}, d.envois.map((e) => h('tr', {},
        h('td', {}, heureFr(e.envoye_le || e.cree_le)),
        h('td', {}, e.mode === 'test' ? h('span', { class: 'badge accent' }, 'Test') : 'Réel'),
        h('td', {}, e.etape === 1 ? 'Initial' : 'Relance'),
        h('td', {}, h('strong', {}, e.entreprise), h('div', { class: 'aide' }, e.destinataire)),
        h('td', {}, badge(STATUTS_ENVOI, e.statut), e.tentatives > 1 ? h('div', { class: 'aide' }, `${e.tentatives} essais`) : null),
        h('td', { class: 'aide' }, [e.code_erreur, e.erreur].filter(Boolean).join(' · '))))))));
}

// ------------------------------------------------------------------ journal
async function vueJournal() {
  const { lignes } = await api('/api/journal');
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Journal des envois'),
      h('p', { class: 'sous-titre' }, 'Contenu de sent_log.csv : une ligne par changement de statut, du plus récent au plus ancien.')),
      h('a', { class: 'bouton', href: '/api/journal.csv?jeton=' + encodeURIComponent(JETON) }, 'Télécharger sent_log.csv')),
    h('div', { class: 'carte' }, lignes.length ? h('div', { class: 'tableau' }, h('table', {},
      h('thead', {}, h('tr', {}, ['Date', 'Prospect', 'Entreprise', 'Email', 'Type', 'Statut', 'Code', 'Message-ID', 'Campagne', 'Mode'].map((t) => h('th', {}, t)))),
      h('tbody', {}, lignes.map((l) => h('tr', {},
        h('td', {}, l.date_envoi), h('td', { class: 'num' }, l.id_prospect), h('td', {}, l.entreprise), h('td', {}, l.email),
        h('td', {}, l.type_email), h('td', {}, l.statut), h('td', {}, l.code_erreur), h('td', { class: 'aide tronque', title: l.message_id }, l.message_id),
        h('td', {}, l.campagne), h('td', {}, l.mode)))))) : h('p', { class: 'vide' }, 'Aucun envoi pour le moment.')));
}

// ------------------------------------------------------------- désinscriptions
async function vueSuppression() {
  const { liste } = await api('/api/suppression');
  const email = h('input', { type: 'email', placeholder: 'adresse@exemple.fr' });
  const MOTIFS = { desinscription: 'Lien de désinscription', reponse_stop: 'Réponse STOP', invalide: 'Adresse en erreur', manuel: 'Ajout manuel' };
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Liste de suppression'),
      h('p', { class: 'sous-titre' }, 'Ces adresses ne recevront plus jamais aucun email. La liste est vérifiée juste avant chaque envoi. Elle ne se vide pas : c\'est le respect du droit d\'opposition.'))),
    h('div', { class: 'carte' }, h('h2', {}, 'Ajouter une adresse'),
      h('p', { class: 'aide' }, 'Pour une demande reçue par téléphone, courrier ou autre canal.'),
      h('div', { class: 'actions' }, email, h('button', { class: 'principal', onclick: (ev) => action(ev.target, async () => {
        await api('/api/suppression', { email: email.value });
        notifier('Adresse ajoutée', 'ok');
        router();
      }) }, 'Ajouter'))),
    h('div', { class: 'carte' }, liste.length ? h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Adresse'), h('th', {}, 'Motif'), h('th', {}, 'Origine'), h('th', {}, 'Date'))),
      h('tbody', {}, liste.map((l) => h('tr', {}, h('td', {}, l.email), h('td', {}, MOTIFS[l.motif] || l.motif), h('td', { class: 'aide' }, l.source), h('td', {}, heureFr(l.cree_le))))))
      : h('p', { class: 'vide' }, 'Liste vide.')));
}

// ------------------------------------------------------------ configuration
async function vueConfiguration() {
  const etat = await api('/api/etat');
  const cfg = etat.config;
  const zone = h('div', {}, h('p', { class: 'aide' }, 'Vérification en cours…'));
  const charger = async (smtp) => {
    const { controles } = await api('/api/controles?mode=reel' + (smtp ? '&smtp=1' : ''));
    zone.replaceChildren(...controles.map((c) => h('div', { class: 'controle ' + (c.ok ? 'ok' : c.bloquant ? 'ko' : 'avert') },
      h('span', { class: 'icone' }, c.ok ? '✓' : c.bloquant ? '✗' : '!'),
      h('div', {}, h('div', {}, c.nom, !c.ok && !c.bloquant ? h('span', { class: 'aide' }, ' (recommandé)') : null), h('div', { class: 'detail' }, c.detail)))));
  };
  const lignes = [
    ['Domaine d\'envoi', cfg.domaine_envoi], ['Expéditeur', `${cfg.expediteur_nom} <${cfg.expediteur_email}>`], ['Répondre à', cfg.repondre_a],
    ['Serveur SMTP', `${cfg.smtp_hote}:${cfg.smtp_port} (${cfg.smtp_securite})`], ['Adresse de test', cfg.email_test],
    ['Landing page', cfg.lien_landing], ['Désinscription', cfg.url_desinscription],
    ['Quota', `${cfg.quota_jour} emails / jour`], ['Intervalle', `${cfg.intervalle_min_s} à ${cfg.intervalle_max_s} s`],
    ['Plage d\'envoi', `${cfg.heure_debut} h – ${cfg.heure_fin} h${cfg.jours_ouvres ? ', jours ouvrés' : ''}`],
    ['Coupe-circuit', `> ${cfg.seuil_erreur_pourcent} % d'erreurs, > ${cfg.seuil_invalides_pourcent} % d'invalides, ${cfg.erreurs_consecutives_max} erreurs d'affilée`],
    ['Boîte de réception (IMAP)', cfg.imap_hote || 'non configurée'],
  ];
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Configuration'),
      h('p', { class: 'sous-titre' }, 'Les réglages se font dans le fichier emailing/.env (jamais dans le code). Redémarrez l\'application après une modification.'))),
    h('div', { class: 'deux' },
      h('div', { class: 'carte' }, h('h2', {}, 'Vérifications avant envoi réel'), zone,
        h('div', { class: 'actions', style: 'margin-top:12px' },
          h('button', { onclick: (ev) => action(ev.target, () => charger(false)) }, 'Revérifier'),
          h('button', { onclick: (ev) => action(ev.target, () => charger(true)) }, 'Tester la connexion SMTP'))),
      h('div', { class: 'carte' }, h('h2', {}, 'Réglages actuels'),
        h('table', {}, h('tbody', {}, lignes.map(([k, v]) => h('tr', {}, h('th', {}, k), h('td', {}, v || '—'))))),
        cfg.imap_hote ? h('div', { class: 'actions', style: 'margin-top:12px' }, h('button', { onclick: (ev) => action(ev.target, async () => {
          const r = await api('/api/boite/relever', {});
          notifier('Boîte relevée : ' + (Object.entries(r.resultat).map(([k, v]) => `${v} ${k}`).join(', ') || 'aucun message'), 'ok');
        }) }, 'Relever la boîte mail maintenant')) : null)),
  );
  charger(false).catch((e) => zone.replaceChildren(h('div', { class: 'bandeau erreur' }, e.message)));
}

router();

// ======================================================= PROSPECTION AUTO
const STATUTS_RECHERCHE = {
  en_cours: ['En cours', 'bleu'], terminee: ['Terminée', 'vert'], interrompue: ['Interrompue', 'orange'],
  erreur: ['Erreur', 'rouge'], annulee: ['Annulée', ''],
};

async function vueProspection() {
  const d = await api('/api/prospection');
  const metier = h('input', { type: 'text', list: 'liste-metiers', placeholder: 'ex. plombier, chauffagiste' });
  const listeMetiers = h('datalist', { id: 'liste-metiers' }, d.metiers.map((m) => h('option', { value: m })));
  const zone = h('input', { type: 'text', placeholder: 'ex. Grenoble, 38000, 38, Isère, région Auvergne-Rhône-Alpes' });
  const nombre = h('input', { type: 'number', min: 1, max: 200, value: 20 });
  const type = h('select', {}, h('option', { value: 'tous' }, 'Toutes'), h('option', { value: 'avec_site' }, 'Avec site web'),
    h('option', { value: 'sans_site' }, 'Sans site web'));
  const source = h('select', {}, h('option', { value: 'osm' }, 'OpenStreetMap (gratuit)'),
    h('option', { value: 'apify', disabled: !d.apify }, 'Google Maps via Apify (payant' + (d.apify ? ')' : ', APIFY_TOKEN manquant)')));
  source.value = d.source === 'apify' && d.apify ? 'apify' : 'osm';
  const offre = h('textarea', { rows: 3, placeholder: 'ex. Création et refonte de sites web pour artisans, livrés en 2 semaines, à partir de 690 €.' });
  offre.value = d.offre || '';
  const autoCampagne = h('input', { type: 'checkbox', checked: true });
  const sortie = h('div');
  const criteres = () => ({ metiers: metier.value, zone: zone.value, nombre: Number(nombre.value), type: type.value,
    source: source.value, offre: offre.value, auto_campagne: autoCampagne.checked });

  const lancer = h('button', { class: 'principal', onclick: (ev) => action(ev.target, async () => {
    const r = await api('/api/prospection', criteres());
    notifier(`Prospection #${r.id} lancée`, 'ok');
    router();
  }) }, 'Lancer la prospection');
  const simuler = h('button', { onclick: (ev) => action(ev.target, async () => {
    sortie.replaceChildren(h('p', { class: 'aide' }, 'Dry-run en cours : visite des sources publiques, cela peut prendre quelques minutes…'));
    const r = await api('/api/prospection/simuler', { ...criteres(), source: 'osm' });
    sortie.replaceChildren(resultatDryRun(r));
  }) }, 'Dry-run (rien n\'est enregistré)');

  const ia = d.ia;
  const enCours = d.recherches.find((r) => r.statut === 'en_cours');
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Prospection automatique'),
      h('p', { class: 'sous-titre' }, 'Métier + zone + nombre : recherche des entreprises, visite de leur site, adresse publiée, analyse IA, email unique. ',
        'Rien n\'est envoyé : chaque email passe par « Validation », puis par une campagne confirmée.'))),
    enCours ? carteRecherche(enCours, true) : null,
    h('div', { class: 'carte' }, h('h2', {}, 'Nouvelle recherche'),
      h('div', { class: 'deux' },
        h('div', {}, h('label', {}, 'Métier(s) ', h('span', { class: 'aide' }, '(séparés par des virgules)')), metier, listeMetiers,
          h('label', {}, 'Zone'), zone,
          h('label', {}, 'Nombre d\'entreprises avec un email prêt'), nombre),
        h('div', {}, h('label', {}, 'Entreprises'), type, h('label', {}, 'Source'), source,
          h('label', { class: 'case' }, autoCampagne, ' Créer une campagne « emails IA » en brouillon à la fin'))),
      h('label', {}, 'Votre offre ', h('span', { class: 'aide' }, '— l\'IA relie ce qu\'elle observe à ce que vous proposez')), offre,
      h('p', { class: 'aide' }, `IA : ${ia.fournisseur} / ${ia.modele}`,
        ia.fournisseur === 'anthropic' ? ` · ≈ ${(ia.cout_estime_par_entreprise * 100).toFixed(2)} centime(s) de dollar par entreprise · plafond ${ia.budget_usd} $ par recherche` : '',
        ` · adresses retenues à partir de ${d.confiance_min}/100 de fiabilité`,
        d.auto_validation ? ' · validation automatique ACTIVÉE pour les emails sans avertissement' : ' · validation humaine obligatoire'),
      h('div', { class: 'actions', style: 'margin-top:12px' }, lancer, simuler), sortie),
    h('div', { class: 'carte' }, h('h2', {}, 'Recherches précédentes'),
      d.recherches.length ? h('div', {}, d.recherches.filter((r) => r !== enCours).map((r) => carteRecherche(r, false)))
        : h('p', { class: 'vide' }, 'Aucune recherche pour le moment.')),
  );
  if (enCours) minuterie = setInterval(async () => {
    const n = await api('/api/prospection').catch(() => null);
    if (n) { const r = n.recherches.find((x) => x.id === enCours.id); if (!r || r.statut !== 'en_cours') router(); else document.getElementById('recherche-' + r.id)?.replaceWith(carteRecherche(r, true)); }
  }, 3000);
}

function carteRecherche(r, detail) {
  const p = r.progression || {};
  const c = r.criteres || {};
  const chiffres = [['Trouvées', p.candidats], ['Doublons écartés', p.doublons], ['Traitées', p.traites], ['Sites visités', p.sites_visites],
    ['Adresse fiable', p.emails], ['Sans adresse fiable', p.sans_email], ['Emails générés', (p.a_valider || 0) + (p.valides_auto || 0)],
    ['Coût IA', `${(p.cout_ia_usd || 0).toFixed(4)} $`]];
  return h('div', { class: 'recherche', id: 'recherche-' + r.id },
    h('div', { class: 'actions' }, h('strong', {}, `#${r.id} · ${(c.metiers || []).join(', ')} · ${p.zone || c.zone}`), badge(STATUTS_RECHERCHE, r.statut),
      h('span', { class: 'aide' }, `${heureFr(r.cree_le)} · ${p.etape || ''}`),
      r.statut === 'en_cours' ? h('button', { class: 'discret', onclick: (ev) => action(ev.target, async () => {
        await api(`/api/prospection/${r.id}/annuler`, {}); notifier('Annulation demandée'); }) }, 'Annuler') : null,
      r.statut !== 'en_cours' ? h('a', { href: `#validation/${r.id}` }, 'Valider les emails') : null,
      r.statut !== 'en_cours' ? h('a', { href: `#suivi/${r.id}` }, 'Suivi') : null,
      r.campagne_id ? h('a', { href: '#campagne/' + r.campagne_id }, 'Campagne') : null),
    h('div', { class: 'mini-chiffres' }, chiffres.map(([l, v]) => h('span', {}, h('b', {}, v ?? 0), ' ', l))),
    r.erreur ? h('div', { class: 'bandeau erreur' }, r.erreur) : null,
    detail && p.journal ? h('ul', { class: 'fil compact' }, p.journal.slice().reverse().slice(0, 12).map((x) => h('li', {}, x))) : null);
}

function resultatDryRun(r) {
  const e = r.estimation_ia;
  return h('div', { class: 'bandeau' },
    h('strong', {}, `Dry-run : ${r.qualifies} entreprise(s) auraient un email prêt. `), r.note,
    h('p', {}, `Vraie exécution : ${e.analyses} analyse(s) IA avec ${e.modele} ≈ ${e.cout_usd} $ · Apify (si choisi) ≈ ${r.estimation_apify_usd} $.`),
    h('div', { class: 'tableau' }, h('table', {},
      h('thead', {}, h('tr', {}, ['Entreprise', 'Ville', 'Site', 'Email', 'Fiabilité', 'Étape', 'Note'].map((t) => h('th', {}, t)))),
      h('tbody', {}, r.entreprises.map((x) => h('tr', {}, h('td', {}, x.entreprise), h('td', {}, x.ville), h('td', {}, x.site ? lienExterne(x.site) : '—'),
        h('td', {}, x.email || '—'), h('td', {}, x.email_confiance ?? '—'), h('td', {}, x.etape_pipeline), h('td', { class: 'aide' }, x.note_statut || '')))))));
}

function lienExterne(url) {
  let t = url; try { t = new URL(url).hostname.replace(/^www\./, ''); } catch (e) { /* ignore */ }
  return /^https?:\/\//i.test(url) ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, t) : t;
}

// ============================================================ VALIDATION
async function vueValidation(param) {
  const statut = sessionStorage.getItem('filtreValidation') || 'en_attente';
  const rid = param || '';
  const d = await api(`/api/messages?statut=${statut}${rid ? '&recherche=' + rid : ''}`);
  const filtre = h('select', { onchange: (ev) => { sessionStorage.setItem('filtreValidation', ev.target.value); router(); } },
    [['en_attente', 'À valider'], ['valide', 'Validés'], ['rejete', 'Rejetés'], ['', 'Tous']].map(([v, t]) => h('option', { value: v }, t)));
  filtre.value = statut;
  const lot = h('button', { onclick: (ev) => action(ev.target, async () => {
    if (!confirm('Valider tous les emails en attente qui n\'ont AUCUN avertissement ?')) return;
    const r = await api('/api/messages/valider-sans-avertissement', {});
    notifier(`${r.valides} email(s) validé(s)`, 'ok'); router();
  }) }, 'Valider ceux sans avertissement');
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Validation des emails', rid ? ` · prospection #${rid}` : ''),
      h('p', { class: 'sous-titre' }, 'Relisez chaque email avant envoi. Un email modifié repasse « à valider ». Seuls les emails validés partent, dans une campagne « emails IA » confirmée.')),
      h('div', { class: 'actions' }, filtre, statut === 'en_attente' ? lot : null, rid ? h('a', { href: '#validation' }, 'Toutes les prospections') : null)),
    d.messages.length ? h('div', {}, d.messages.map(carteMessage)) : h('div', { class: 'carte' }, h('p', { class: 'vide' }, 'Aucun email dans cette liste.')));
}

function carteMessage(m) {
  const a = m.analyse || {};
  const ro = m.envoye;
  const objet1 = h('input', { type: 'text', value: m.objet1, disabled: ro });
  const corps1 = h('textarea', { rows: 9, disabled: ro }); corps1.value = m.corps1;
  const objet2 = h('input', { type: 'text', value: m.objet2, disabled: ro });
  const corps2 = h('textarea', { rows: 5, disabled: ro }); corps2.value = m.corps2;
  const statutBadge = { en_attente: ['À valider', 'orange'], valide: ['Validé', 'vert'], rejete: ['Rejeté', ''] };
  const faire = (chemin, corps = {}) => (ev) => action(ev.target, async () => { await api(chemin, corps); notifier('Fait', 'ok'); router(); });
  return h('div', { class: 'carte' },
    h('div', { class: 'entete' }, h('div', {},
      h('h2', {}, m.entreprise, ' ', badge(statutBadge, m.statut), m.envoye ? h('span', { class: 'badge vert' }, 'Déjà envoyé') : null),
      h('p', { class: 'aide' }, [m.metier, m.ville].filter(Boolean).join(' · '), ' · ', m.site ? lienExterne(m.site) : 'pas de site', ' · ',
        h('strong', {}, m.email), ` (fiabilité ${m.email_confiance ?? '—'}/100, source : `, m.email_source && /^https?:/.test(m.email_source) ? lienExterne(m.email_source) : (m.email_source || '—'), ')',
        m.supprime ? h('span', { class: 'badge rouge' }, ' liste de suppression') : null))),
    h('div', { class: 'deux' },
      h('div', {},
        h('h3', {}, 'Analyse'),
        h('p', {}, h('b', {}, 'Activité : '), a.activite || '—'),
        a.prestations && a.prestations.length ? h('p', {}, h('b', {}, 'Prestations : '), a.prestations.join(', ')) : null,
        h('p', {}, h('b', {}, 'Présence en ligne : '), a.presence_en_ligne || '—'),
        h('p', {}, h('b', {}, 'Site : '), a.qualite_site || '—'),
        h('p', {}, h('b', {}, 'Opportunité : '), (a.angle || {}).resume || '—', h('br'), h('span', { class: 'aide' }, (a.angle || {}).justification || '')),
        h('h3', {}, 'Observations et preuves'),
        h('ul', {}, (a.observations || []).map((o) => h('li', {}, o.fait, h('br'), h('span', { class: 'aide' }, 'preuve : « ' + o.preuve + ' »')))),
        m.avertissements.length ? h('div', { class: 'bandeau alerte' }, h('strong', {}, 'À vérifier'), h('ul', {}, m.avertissements.map((x) => h('li', {}, x)))) : null),
      h('div', {},
        h('label', {}, 'Email 1 · objet'), objet1,
        h('label', {}, 'Texte ', h('span', { class: 'aide' }, '(« Bonjour », signature, mentions et désinscription ajoutés automatiquement)')), corps1,
        h('label', {}, 'Relance · objet'), objet2, h('label', {}, 'Texte'), corps2)),
    ro ? null : h('div', { class: 'actions', style: 'margin-top:12px' },
      m.statut !== 'valide' ? h('button', { class: 'principal', onclick: faire(`/api/messages/${m.id}/valider`) }, 'Valider') : null,
      h('button', { onclick: (ev) => action(ev.target, async () => {
        await api(`/api/messages/${m.id}`, { objet1: objet1.value, corps1: corps1.value, objet2: objet2.value, corps2: corps2.value });
        notifier('Modifications enregistrées (à valider)', 'ok'); router(); }) }, 'Enregistrer mes modifications'),
      h('button', { onclick: (ev) => action(ev.target, async () => {
        if (!confirm('Regénérer cet email (nouvel appel IA) ?')) return;
        const r = await api(`/api/prospects/${m.prospect_id}/regenerer`, {});
        notifier(`Regénéré${r.cout_usd ? ` (${r.cout_usd.toFixed(4)} $)` : ''}`, 'ok'); router(); }) }, 'Regénérer'),
      m.statut !== 'rejete' ? h('button', { class: 'discret', onclick: faire(`/api/messages/${m.id}/rejeter`) }, 'Rejeter') : null,
      m.statut !== 'en_attente' ? h('button', { class: 'discret', onclick: faire(`/api/messages/${m.id}/attente`) }, 'Remettre à valider') : null));
}

// ================================================================ SUIVI
async function vueSuivi(param) {
  const statut = sessionStorage.getItem('filtreSuivi') || '';
  const rid = param || '';
  const d = await api(`/api/suivi?statut=${statut}${rid ? '&recherche=' + rid : ''}`);
  const puces = h('div', { class: 'actions' },
    h('button', { class: statut === '' ? 'principal' : '', onclick: () => { sessionStorage.setItem('filtreSuivi', ''); router(); } },
      `Tous (${Object.values(d.compteurs).reduce((a, b) => a + b, 0)})`),
    d.statuts.map(([k, l]) => h('button', { class: statut === k ? 'principal' : '', onclick: () => { sessionStorage.setItem('filtreSuivi', k); router(); } },
      `${l} (${d.compteurs[k]})`)));
  const COULEURS = { envoye: 'bleu', repondu: 'vert', a_relancer: 'orange', desinscrit: '', invalide: 'rouge', a_valider: 'orange', genere: 'vert' };
  const colonnes = ['Entreprise', 'Secteur', 'Ville', 'Site', 'Email', 'Source', 'Fiabilité', 'Analyse', 'Opportunité', 'Email généré',
    'Statut', 'Envoi', 'Premier contact', 'Réponse', 'Relance'];
  vue.replaceChildren(
    h('div', { class: 'entete' }, h('div', {}, h('h1', {}, 'Suivi de la prospection', rid ? ` · #${rid}` : ''),
      h('p', { class: 'sous-titre' }, 'Une ligne par entreprise. Le statut est calculé à partir des envois, réponses et désinscriptions réels.')),
      rid ? h('a', { href: '#suivi' }, 'Toutes les prospections') : null),
    h('div', { class: 'carte' }, puces),
    h('div', { class: 'carte' }, d.lignes.length ? h('div', { class: 'tableau' }, h('table', { class: 'serre' },
      h('thead', {}, h('tr', {}, colonnes.map((c) => h('th', {}, c)))),
      h('tbody', {}, d.lignes.map((l) => h('tr', {},
        h('td', {}, h('strong', {}, l.entreprise), l.note ? h('div', { class: 'aide' }, l.note) : null),
        h('td', {}, l.secteur), h('td', {}, l.ville), h('td', {}, l.site ? lienExterne(l.site) : '—'),
        h('td', {}, l.email || '—'), h('td', { class: 'aide' }, l.source ? (/^https?:/.test(l.source) ? lienExterne(l.source) : l.source) : '—'),
        h('td', {}, l.fiabilite ?? '—'), h('td', { class: 'aide' }, l.analyse || '—'), h('td', {}, l.opportunite || '—'),
        h('td', {}, l.message_id ? h('a', { href: `#validation/${l.recherche_id || ''}` }, l.email_genere) : '—'),
        h('td', {}, h('span', { class: 'badge ' + (COULEURS[l.statut] || '') }, l.statut_libelle)),
        h('td', {}, l.statut_envoi), h('td', {}, l.premier_contact ? heureFr(l.premier_contact) : '—'),
        h('td', {}, l.statut_reponse), h('td', {}, l.statut_relance)))))) : h('p', { class: 'vide' }, 'Aucune entreprise dans cette liste.')));
}
