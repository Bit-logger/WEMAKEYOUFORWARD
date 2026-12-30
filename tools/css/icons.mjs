// Makes static/js/icons.js: only the icons that JOBFLEX uses (the whole Lucide library is 350 KB on every page).
// Every quoted word in templates/, static/js/ and *.py that is the name of an icon is taken, so names that are
// chosen in Python or JavaScript are found too. tests/test_self_hosted_assets.py fails when an icon is missing.
import { readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url)), root = join(here, '..', '..');
const { icons } = createRequire(import.meta.url)('lucide/dist/umd/lucide.min.js');
const version = JSON.parse(readFileSync(join(here, 'package.json'), 'utf8')).devDependencies.lucide;
const pascal = name => name.replace(/(^|-)(\w)/g, (_, dash, letter) => letter.toUpperCase());

const files = [
  ...readdirSync(root).filter(f => f.endsWith('.py')),
  ...['templates', 'static/js'].flatMap(dir => readdirSync(join(root, dir), { recursive: true }).map(f => join(dir, f)))]
  .filter(f => /\.(py|html|js)$/.test(f) && !/icons\.js$|vendor/.test(f));
const used = new Set();
for (const file of files)
  for (const [name] of readFileSync(join(root, file), 'utf8').matchAll(/(?<=['"`])[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?=['"`])/g))
    if (icons[pascal(name)]) used.add(name);

const rows = [...used].sort().map(name => `${JSON.stringify(name)}:${JSON.stringify(icons[pascal(name)][2])}`);
writeFileSync(join(root, 'static/js/icons.js'), `/* Made by tools/css/icons.mjs, do not edit. Icons: Lucide ${version}, ISC licence, https://lucide.dev/license */
(function () {
  const icons = {
${rows.join(',\n')}
  };
  const NS = 'http://www.w3.org/2000/svg';
  const LOOK = { xmlns: NS, width: 24, height: 24, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
    'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
  function draw(tag, values, parts) {
    const node = document.createElementNS(NS, tag);
    Object.entries(values).forEach(([name, value]) => node.setAttribute(name, value));
    (parts || []).forEach(part => node.appendChild(draw(...part)));
    return node;
  }
  /* <i data-lucide="search" class="w-4"> becomes the drawing; one that is there already stays */
  function createIcons() {
    document.querySelectorAll('[data-lucide]').forEach(el => {
      const name = el.getAttribute('data-lucide');
      if (!Object.hasOwn(icons, name)) { if (name) console.warn('No icon "' + name + '": run npm run icons in tools/css'); return; }
      if (el.tagName === 'svg' && el.classList.contains('lucide-' + name)) return;
      const own = Object.fromEntries(Array.from(el.attributes, a => [a.name, a.value]));
      const kept = Array.from(el.classList).filter(c => !c.startsWith('lucide'));
      el.replaceWith(draw('svg', { ...LOOK, ...own, class: ['lucide', 'lucide-' + name, ...kept].join(' ') }, icons[name]));
    });
  }
  window.lucide = { createIcons };
})();
`);
writeFileSync(join(here, 'icon-names.txt'), Object.keys(icons).sort().join('\n') + '\n');
console.log(`${used.size} icons`);
