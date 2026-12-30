// Ouvre la carte d'un département dans Chrome et contrôle ce qu'on y voit.
//   npm install --no-save playwright-core && node tests/page.mjs sites/35
import {chromium} from 'playwright-core';
import {createServer} from 'node:http';
import {readFile} from 'node:fs/promises';
import {join, extname, basename} from 'node:path';

const dossier = process.argv[2], types = {'.html': 'text/html; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon'};
const serveur = createServer(async (q, r) => {
  const nom = q.url == '/' ? 'index.html' : basename(q.url.split('?')[0]);
  try { const f = await readFile(join(dossier, nom)); r.writeHead(200, {'content-type': types[extname(nom)] || 'text/plain'}).end(f); }
  catch { r.writeHead(404).end(); }
}).listen(0);
const nav = await chromium.launch(process.env.CHROME ? {executablePath: process.env.CHROME} : {channel: 'chrome'});
const page = await nav.newPage({viewport: {width: 1300, height: 850}}), fautes = [];
page.on('pageerror', e => fautes.push('erreur de la page : ' + e.message));
// Lecture fabriquée du connecteur (Côtes-d'Armor) : 1 mm par heure partout, sauf 2 mm aux points des villes des secteurs
let lue = 0;
await page.route('**/commun/pluie-communes.json', async r => {
  const points = JSON.parse((await readFile(join(dossier, 'index.html'), 'utf8')).match(/"points":(\[\[.*?\]\])/)[1]), debut = Math.floor(Date.now() / 864e5) * 86400;
  lue++;
  await r.fulfill({headers: {'access-control-allow-origin': '*'}, json: {lu_le: new Date().toISOString(), time: Array.from({length: 144}, (_, k) => debut + 3600 * k),
    points: [...points, [48.51, -2.77]], pluie: [...points.map(() => Array(144).fill(10)), Array(144).fill(20)], communes: {22278: points.length}}});
});
// Débits en direct fabriqués : 1 m³/s par le connecteur (sauf en panne), 2 m³/s par Hub'Eau
let debitsLus = 0, panne = false;
await page.route('**/commun/debits.json', async r => {
  const codes = (await readFile(join(dossier, 'index.html'), 'utf8')).match(/"[A-Z]\d{7}"/g).map(c => c.slice(1, -1));
  if (panne) return r.fulfill({status: 503});
  debitsLus++;
  await r.fulfill({headers: {'access-control-allow-origin': '*'}, json: {debits: Object.fromEntries(codes.map(c => [c, [Math.floor(Date.now() / 1000) - 600, 1000]]))}});
});
await page.route('**/hydrometrie/observations_tr*', r => r.fulfill({headers: {'access-control-allow-origin': '*'}, json: {data: [{date_obs: new Date(Date.now() - 6e5).toISOString(), resultat_obs: 2000}]}}));
await page.goto(`http://localhost:${serveur.address().port}/`);

const vu = await page.evaluate(() => {
  const c = document.getElementById('com').getBBox(), n = s => document.querySelectorAll(s).length;
  return {titre: document.title, phrase: document.getElementById('phrase').innerText, communes: n('#com path'),
    cadre: [c.x, c.y, c.x + c.width, c.y + c.height].map(Math.round)};
});
console.log(vu, fautes);
if (!vu.communes) { console.error('Page vide'); process.exit(1); }
if (vu.cadre[0] < 0 || vu.cadre[1] < 0 || vu.cadre[2] > 1000 || vu.cadre[3] > 750) fautes.push('le département dépasse de la carte');

// Part de la carte à la couleur de la mer
const image = (await page.locator('main').screenshot()).toString('base64');
const mer = await page.evaluate(async i => {
  const p = new Image(); p.src = 'data:image/png;base64,' + i; await p.decode();
  const t = Object.assign(document.createElement('canvas'), {width: p.width, height: p.height}).getContext('2d');
  t.drawImage(p, 0, 0);
  const d = t.getImageData(0, 0, p.width, p.height).data; let n = 0;
  for (let k = 0; k < d.length; k += 4) n += Math.abs(d[k] - 191) + Math.abs(d[k + 1] - 224) + Math.abs(d[k + 2] - 242) < 6;
  return Math.round(400 * n / d.length);
}, image);
console.log(`Mer : ${mer} % de la carte`);
for (const b of await page.$$('nav button')) {
  await b.click();
  const e = await page.evaluate(() => ({points: document.querySelectorAll('#pts > *').length, leg: document.getElementById('leg').innerText.replace(/\s+/g, ' ')}));
  console.log((await b.innerText()).replace(/\s+/g, ' '), '|', e.points, 'points |', e.leg);
}
// Pluie prévue relue à l'ouverture : 102 heures, au point de chaque commune, et sa source affichée
if (lue) {
  await page.click('nav [data-k=prev]');
  const total = async n => { await page.fill('#q', n); await page.dispatchEvent('#q', 'change'); return page.evaluate(() => document.getElementById('fiche').innerText.match(/Pluie prévue, 4 jours\s+(\d+) mm/)?.[1]); };
  const vus = [await total('Saint-Brieuc'), await total('Paimpol'), await page.evaluate(() => document.getElementById('d-prev').textContent.includes('Données : Météo-France, via Open-Meteo'))];
  console.log('Pluie du connecteur :', vus);
  if (vus.join() != '204,102,true') fautes.push('pluie du connecteur mal reprise');
}
// Débit en direct : le connecteur d'abord (Côtes-d'Armor), Hub'Eau s'il est en panne
const enDirect = async () => {
  await page.click('nav [data-k=riv]');
  await page.fill('#q', await page.evaluate(() => document.querySelector('#noms option').value));
  await page.dispatchEvent('#q', 'change');
  return page.waitForSelector('#fiche .dir:not([hidden])', {timeout: 5000}).then(() => page.evaluate(() => [...document.querySelectorAll('#fiche .dir')].map(e => e.textContent).join(' : ')), () => 'rien');
};
const vif = await enDirect();
panne = true; await page.reload();
const relais = await enDirect();
console.log('Débit en direct :', vif, '| secours', relais, '| lectures du connecteur', debitsLus);
if (!/^En direct.* : 1\D/.test(vif.replace(/,0+/, '')) && lue || !/ : 2\D/.test(relais.replace(/,0+/, '')) || debitsLus > 1 || (lue && !debitsLus)) fautes.push('débit en direct mal repris');
// Frise : 12 mois, puis les 30 derniers jours, puis le dernier jour pour les rivières seulement
for (const [k, attendu] of [['riv', 2], ['nap', 1], ['pluie', 1], ['cumul', 1]]) {
  await page.click(`nav [data-k=${k}]`);
  const [barres, recentes] = await page.evaluate(() => ['#frise button', '#frise .rec'].map(s => document.querySelectorAll(s).length));
  if (barres != 12 + attendu || recentes != attendu) fautes.push(`frise ${k} : ${barres} barres, dont ${recentes} récentes`);
}
// Fiche d'une commune, puis tous les textes de la notice
await page.fill('#q', await page.evaluate(() => document.querySelector('#noms option').value));
await page.press('#q', 'Enter');
await page.dispatchEvent('#q', 'change');
const textes = await page.evaluate(() => document.querySelector('.app').innerText + document.getElementById('dNotice').textContent);
for (const m of textes.matchAll(/.{0,60}(NaN|undefined|Infinity|__[A-Z]).{0,40}/g)) fautes.push('texte cassé : ' + m[0]);
console.log(textes.match(/Vérification :[^«]*?(incertaine|département)[^.]*\.[^.]*\./i)?.[0]);

await nav.close(); serveur.close();
if (fautes.length) { console.error(fautes.join('\n')); process.exit(1); }
