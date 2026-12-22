// Prüft, ob ein Treffer der Kartensuche wirklich zur gesuchten Adresse gehört (PLZ, Ort, Straße, Hausnummer).

import { cleanForGeocode } from './address.js';

/** Vergleichsform: "Mühlenstraße" = "MUEHLENSTR." = "Muhlenstrasse" */
function fold(s) {
  return String(s || '')
    .toLowerCase()
    .replace(/ß/g, 'ss')
    .normalize('NFD').replace(/[\u0300-\u036f]/g, '')
    .replace(/([aou])e/g, '$1')
    .replace(/strasse|str(?![\p{L}])/gu, 'str')
    .replace(/[^\p{L}\d]+/gu, '');
}

const HNR_END = /^(.*?[^\d\s,])[\s,]*(\d{1,4}\s?[a-z]?(?:\s?[-/+]\s?\d{1,4}\s?[a-z]?)?)$/iu;

/** "Firma, Hauptstr. 6-8, 31134 Hildesheim" → { street, houseNumber, postcode, city } */
export function parseAddress(address, defaultCity = '') {
  const s = cleanForGeocode(address);
  const m = s.match(/(?:^|[\s,])(\d{5})\s+(\p{L}[^,]*)/u) || s.match(/(?:^|,\s*)(\d{4})\s+(\p{L}[^,]*)/u);
  const parts = (m ? s.slice(0, m.index) : s).split(',').map((p) => p.trim()).filter(Boolean);
  let street = '';
  let houseNumber = '';
  let at = -1;
  for (let i = parts.length - 1; i >= 0 && at < 0; i--) {
    const h = parts[i].match(HNR_END);
    if (h) { street = h[1]; houseNumber = h[2]; at = i; }
  }
  if (at < 0) {
    at = m ? parts.length - 1 : 0;
    street = parts[at] || '';
  }
  return {
    street: street.trim(),
    houseNumber: houseNumber.toLowerCase().replace(/\s/g, ''),
    postcode: m ? m[1] : '',
    city: (m ? m[2] : parts[at + 1] || defaultCity || '').trim(),
  };
}

function sameCity(a, b) {
  const words = (x) => String(x || '').split(/[\s\-/(),]+/).map(fold).filter(Boolean);
  const x = words(a);
  const y = words(b);
  if (!x.length || !y.length) return false;
  const [short, long] = x.length <= y.length ? [x, y] : [y, x];
  return short.every((w, i) => w === long[i]); // "Hildesheim" = "Hildesheim-Bavenstedt"
}

/** "6-8" → [6,8]; "12a" → [12,12] */
function range(nr) {
  const n = (String(nr).match(/\d+/g) || []).map(Number);
  return n.length ? [n[0], n[1] > n[0] ? n[1] : n[0]] : null;
}

/** 2 = gleiche Hausnummer (auch Bereich 6-8 ↔ 6), 1 = gleiche Zahl, anderer Buchstabe (12a ↔ 12), 0 = andere */
function houseMatch(want, have) {
  let best = 0;
  for (const part of String(have || '').toLowerCase().replace(/\s/g, '').split(/[;,]/)) {
    if (!part) continue;
    if (part === want) return 2;
    const a = range(want);
    const b = range(part);
    if (!a || !b || a[0] > b[1] || b[0] > a[1]) continue;
    const isRange = a[0] !== a[1] || b[0] !== b[1];
    const sameSide = (a[0] - b[0]) % 2 === 0; // gerade/ungerade = Straßenseite
    if (isRange ? sameSide : false) best = 2;
    else if (!isRange) best = Math.max(best, 1);
  }
  return best;
}

/**
 * Treffer c { road, houseNumber, postcode, city, precision, label } gegen die gewünschte Adresse prüfen.
 * Liefert null, wenn er am falschen Ort liegt, sonst { precision, score } (kleinerer score = besser).
 * 'house' gibt es nur, wenn PLZ (bzw. Ort), Straße und Hausnummer übereinstimmen.
 */
export function assess(want, c) {
  const plz = !!want.postcode && want.postcode === c.postcode;
  const city = [c.city, ...(c.places || [])].some((x) => sameCity(want.city, x));
  if (want.postcode ? !plz && !city : want.city && !city) return null;
  const sure = want.postcode ? plz : true;

  const station = /^(packstation|postfiliale|paketbox)/i.test(want.street);
  if (station) {
    const hit = sure && want.houseNumber && new RegExp(`(^|\\D)${want.houseNumber.replace(/\D/g, '')}(\\D|$)`).test(c.name || '');
    return hit ? { precision: 'house', score: 0 } : { precision: 'area', score: 8 };
  }
  const road = !!want.street && fold(want.street) === fold(c.road);
  if (!road) return { precision: 'area', score: sure ? 8 : 9 };
  const nr = want.houseNumber ? houseMatch(want.houseNumber, c.houseNumber) : 0;
  if (nr === 2 && sure) return { precision: 'house', score: 0 };
  return { precision: 'street', score: (sure ? 1 : 4) + (2 - nr) };
}
