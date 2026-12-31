# CSS and icon files

JOBFLEX serves its own styling and icon code. No page loads scripts from another website (Stripe is still allowed,
for payments).

| File on the site | What it is | Where it comes from |
|---|---|---|
| `static/css/tailwind.css` | Utility classes used by the pages | Built from `tools/css/` with Tailwind CSS 3.4.17 |
| `static/js/icons.js` | The icons that our pages use, and the code that draws them | Made by `tools/css/icons.mjs` from the npm package `lucide` 0.468.0 (ISC licence) |

## When to rebuild the CSS

Rebuild after you:

- use a Tailwind class in `templates/` or `static/js/` that was not used before, or
- change a colour, font or corner size in `tools/css/tailwind.config.js`.

If a new class seems to do nothing, the CSS was not rebuilt.

## How to rebuild

You need Node.js. From the project folder:

```
cd tools/css
npm ci --ignore-scripts
npm run build
```

Then commit `static/css/tailwind.css`. `npm ci` installs the exact versions in `package-lock.json`.
`tools/` is not sent to Azure, and `node_modules/` is not committed.

Write class names in full. Tailwind reads the files as text, so `'text-' + colour` is not found; use
`ok ? 'text-mint' : 'text-rose'`.

`tailwind.css` must stay the last stylesheet in `templates/base.html`, so its classes win over the other CSS files.

## Icons

`static/js/icons.js` holds only the icons that are used (36 KB; the whole library is 350 KB). After you use a new icon name
from https://lucide.dev, run this and commit the file:

```
cd tools/css
npm ci --ignore-scripts
npm run icons
```

`tests/test_self_hosted_assets.py` fails when an icon is missing. For a newer Lucide, change the version in
`tools/css/package.json`, run `npm install --ignore-scripts`, then `npm run icons`.

## Scripts of one page

`static/js/geo-picker.js` (choosing a place) is loaded only by the pages that have a place field. Add it to the `scripts`
block of a new page that needs it.

## Rules for admin pages

Pages under the secret admin address have a stricter policy (`security.py`): code runs only from `static/`, or from a
`<script nonce="{{ csp_nonce() }}">` block. `onclick="..."` and similar attributes are blocked. Use a `data-...`
attribute and handle it in `static/js/`. `tests/test_self_hosted_assets.py` checks this.

Public, employer and seeker pages still use inline scripts and `onclick`, so their policy keeps `'unsafe-inline'`.
