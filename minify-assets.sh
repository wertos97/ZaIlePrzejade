#!/bin/bash
# Build minified assets from the readable sources.
# Requires Node.js (npx esbuild); run after editing app.js/route.js/style.css/pages.css.
set -e

npx --yes esbuild public/app.js --minify-whitespace --minify-syntax --outfile=public/app.min.js
npx --yes esbuild public/js/route.js --minify-whitespace --minify-syntax --outfile=public/js/route.min.js
npx --yes esbuild public/style.css --minify --outfile=public/style.min.css
npx --yes esbuild public/pages.css --minify --outfile=public/pages.min.css
