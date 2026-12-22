import test from 'node:test';
import assert from 'node:assert/strict';
import { assess, parseAddress } from '../js/match.js';
import { geocode } from '../js/geocode.js';
import { dropUncheckedPositions, remember } from '../js/memory.js';

const W = (a, c) => parseAddress(a, c);
const C = (road, houseNumber, postcode, city, x = {}) => ({ road, houseNumber, postcode, city, ...x });
const p = (a, c) => assess(W(a), c)?.precision ?? null;

test('Adresse zerlegen', () => {
  assert.deepEqual(W('Daimlerring 61, 31135 Hildesheim'), { street: 'Daimlerring', houseNumber: '61', postcode: '31135', city: 'Hildesheim' });
  assert.deepEqual(W('Firma X, Hauptstr. 6 - 8, D-31134 Hildesheim'), { street: 'Hauptstraße', houseNumber: '6-8', postcode: '31134', city: 'Hildesheim' });
  assert.equal(W('Straße des 17. Juni 135, 10623 Berlin').houseNumber, '135');
  assert.equal(W('Hauptstr.5 31134 Hildesheim').houseNumber, '5');
  assert.equal(W('Hauptstr. 12 a', 'Hildesheim').city, 'Hildesheim');
  assert.equal(W('Hauptstr. 12 a').houseNumber, '12a');
});

test('Nur PLZ + Straße + Hausnummer gelten als genaues Haus', () => {
  const a = 'Daimlerring 61, 31135 Hildesheim';
  assert.equal(p(a, C('Daimlerring', '61', '31135', 'Hildesheim')), 'house');
  assert.equal(p(a, C('Daimlerring', '61', '41065', 'Mönchengladbach')), null);
  assert.equal(p(a, C('Daimlerring', '61', '31137', 'Hildesheim')), 'street');
  assert.equal(p(a, C('Daimlerring', '', '31135', 'Hildesheim')), 'street');
  assert.equal(p(a, C('Daimlerring', '16', '31135', 'Hildesheim')), 'street');
  assert.equal(p(a, C('Daimlerstraße', '61', '31135', 'Hildesheim')), 'area');
  assert.equal(p('Bergstr. 5, 31134 Hildesheim', C('Burgstraße', '5', '31134', 'Hildesheim')), 'area');
});

test('Schreibweisen und Hausnummernbereiche', () => {
  assert.equal(p('MUEHLENSTR. 5, 31134 HILDESHEIM', C('Mühlenstraße', '5', '31134', 'Hildesheim')), 'house');
  assert.equal(p('Muhlenstrasse 5, 31134 Hildesheim', C('Mühlenstraße', '5', '31134', 'Hildesheim')), 'house');
  assert.equal(p('Mühlenstr. 6-8, 31134 Hildesheim', C('Mühlenstraße', '6', '31134', 'Hildesheim')), 'house');
  assert.equal(p('Mühlenstr. 6, 31134 Hildesheim', C('Mühlenstraße', '6;8', '31134', 'Hildesheim')), 'house');
  assert.equal(p('Mühlenstr. 7, 31134 Hildesheim', C('Mühlenstraße', '6-8', '31134', 'Hildesheim')), 'street');
  assert.equal(p('Mühlenstr. 12a, 31134 Hildesheim', C('Mühlenstraße', '12', '31134', 'Hildesheim')), 'street');
});

const hit = (road, nr, plz, city, lat) => ({ lat: String(lat), lon: '9.9', display_name: `${road} ${nr}, ${plz} ${city}`, category: 'building', addresstype: 'building', address: { road, house_number: nr, postcode: plz, city } });

test('geocode: falscher Ort steht vorn → wird verworfen', async () => {
  const old = globalThis.fetch;
  try {
    globalThis.fetch = async () => ({ ok: true, json: async () => [hit('Daimlerring', '61', '41065', 'Mönchengladbach', 51.2), hit('Daimlerring', '61', '31135', 'Hildesheim', 52.17)] });
    const r = await geocode('Daimlerring 61, 31135 Hildesheim');
    assert.equal(r.length, 1);
    assert.equal(r[0].lat, 52.17);
    assert.equal(r[0].precision, 'house');
    globalThis.fetch = async () => ({ ok: true, json: async () => [hit('Siemensstraße', '3', '41065', 'Mönchengladbach', 51.2)] });
    assert.deepEqual(await geocode('Siemensstr. 3, 31135 Hildesheim'), []);
  } finally { globalThis.fetch = old; }
});

test('Umstellung: ungeprüfte Punkte weg, von Hand gesetzte bleiben, nur einmal', () => {
  const d = {
    book: { a: { address: 'A 1', count: 5, lat: 1, lon: 1, precision: 'house' }, b: { address: 'B 1', lat: 2, lon: 2, precision: 'manual' } },
    stops: [{ address: 'A 1', lat: 1, lon: 1, precision: 'house', status: 'pending' }],
    tours: [{ stops: [{ address: 'A 1', lat: 1, lon: 1, precision: 'house' }] }],
  };
  assert.equal(dropUncheckedPositions(d), true);
  assert.equal(d.book.a.lat, null);
  assert.equal(d.book.a.count, 5);
  assert.equal(d.book.b.lat, 2);
  assert.equal(d.stops[0].pending, 'geo');
  assert.equal(d.tours[0].stops[0].lat, null);
  assert.equal(dropUncheckedPositions(d), false);
});

test('Ungefähre Position kommt nicht ins Adressbuch', () => {
  const book = {};
  remember(book, { address: 'A 1', lat: 1, lon: 1, precision: 'area' });
  assert.equal(Object.values(book)[0].lat, null);
});
