#!/bin/bash
# Generate favicon.svg, og-image.svg and og-image.png from the single source
# of truth: public/logo.svg
# Run: bash generate-assets.sh
# This ensures that editing public/logo.svg propagates to:
#   - public/favicon.svg (favicon)
#   - public/og-image.svg (static OG image)
#   - public/og-image.png (raster OG image for social crawlers)
#   - dynamic SVG fallback (server.py injects logo.svg at runtime)

set -e

LOGO="public/logo.svg"
FAVICON="public/favicon.svg"
OG_IMAGE="public/og-image.svg"
OG_IMAGE_PNG="public/og-image.png"

if [ ! -f "$LOGO" ]; then
    echo "✗ Error: $LOGO not found"
    exit 1
fi

echo "=== Generating assets from $LOGO ==="

# Extract and clean the inner content of logo.svg (strip the <svg> wrapper
# and remove Inkscape/editor metadata that is not needed in production assets)
LOGO_INNER=$(python3 -c "
import re, sys
with open('$LOGO', 'r', encoding='utf-8') as f:
    content = f.read()
# Remove XML declaration (must be first)
content = re.sub(r'<\?xml[^>]*\?>', '', content, count=1)
# Remove the <svg ...> opening tag and </svg> closing tag
content = re.sub(r'<svg[^>]*>', '', content, count=1)
content = re.sub(r'</svg>', '', content)
# Remove Inkscape/Sodipodi editor metadata (namedview, grid, empty defs)
content = re.sub(r'<sodipodi:namedview.*?</sodipodi:namedview>', '', content, flags=re.S)
content = re.sub(r'<inkscape:grid[^>]*/>', '', content)
# Remove any <defs>...</defs> or self-closing <defs ... /> (with or without attributes)
content = re.sub(r'<defs[^>]*>\s*</defs>', '', content)
content = re.sub(r'<defs[^>]*/>', '', content)
# Remove id= attributes (not needed, keeps output clean)
# NOTE: style= attributes are KEPT because they may override fill colors
# (e.g. the bus headlights use style="fill:#ff5555" to override the base fill)
content = re.sub(r'\s+id=\"[^\"]*\"', '', content)
# Collapse multiple blank lines
content = re.sub(r'\n\s*\n+', '\n', content)
print(content.strip())
")

# 1. Generate favicon.svg - embed logo inline (no external <image> reference)
#    This works offline and in all browsers (some don't load external images in favicons)
cat > "$FAVICON" <<EOF
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
$LOGO_INNER
</svg>
EOF
echo "✓ $FAVICON"

# 2. Generate og-image.svg - static OG image with logo embedded inline
#    Layout mirrors the raster OG card; keep in sync with server/og_image.py.
cat > "$OG_IMAGE" <<EOF
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630">
  <defs>
    <linearGradient id="panel" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#1a5276"/>
      <stop offset="100%" stop-color="#123f5e"/>
    </linearGradient>
    <filter id="shadow" x="-20%" y="-20%" width="140%" height="140%">
      <feDropShadow dx="0" dy="14" stdDeviation="14" flood-color="#142d46" flood-opacity="0.35"/>
    </filter>
  </defs>
  <rect width="1200" height="630" fill="#f5f5f5"/>
  <rect x="712" y="36" width="452" height="558" rx="30" fill="url(#panel)" filter="url(#shadow)"/>

  <text x="64" y="80" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="24" font-weight="bold" fill="#1a5276">TARYFA ODLEGŁOŚCIOWA</text>
  <line x1="64" y1="110" x2="672" y2="110" stroke="#d6e6f5" stroke-width="2"/>
  <line x1="64" y1="224" x2="64" y2="337" stroke="#2874a6" stroke-width="3"/>
  <circle cx="64" cy="203" r="21" fill="#1a5276"/>
  <text x="64" y="209" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="17" font-weight="bold" fill="#ffffff" text-anchor="middle">A</text>
  <circle cx="64" cy="358" r="21" fill="#1a5276"/>
  <text x="64" y="364" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="17" font-weight="bold" fill="#ffffff" text-anchor="middle">B</text>
  <text x="128" y="190" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="40" font-weight="bold" fill="#333333">Szpital Uniwersytecki /</text>
  <text x="128" y="235" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="40" font-weight="bold" fill="#333333">Instytut Pediatrii</text>
  <text x="128" y="345" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="40" font-weight="bold" fill="#333333">Kaszów Krzyżówka</text>
  <text x="128" y="390" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="40" font-weight="bold" fill="#333333">do Nowej Wsi Szlacheckiej</text>
  <line x1="64" y1="520" x2="672" y2="520" stroke="#d6e6f5" stroke-width="2"/>
  <g transform="translate(64,552) scale(0.9)">
$LOGO_INNER
  </g>
  <text x="134" y="587" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="30" font-weight="bold" fill="#1a5276">zaileprzeja.de</text>

  <text x="752" y="160" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="32" font-weight="bold" fill="#ffffff">KRAKÓW</text>
  <line x1="752" y1="190" x2="1124" y2="190" stroke="#5dade2" stroke-width="2"/>
  <text x="752" y="239" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="26" font-weight="bold" fill="#e8f4fd">NORMALNY</text>
  <text x="752" y="380" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="22" font-weight="bold" fill="#e8f4fd">CENA</text>
  <text x="752" y="515" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="128" font-weight="bold" fill="#ffffff">19,50</text>
  <text x="1092" y="515" font-family="Selawik, 'Segoe UI', Arial, Helvetica, sans-serif" font-size="35" font-weight="bold" fill="#e8f4fd">zł</text>
</svg>
EOF
echo "✓ $OG_IMAGE"

# 3. Raster OG image: social crawlers reject SVG. The PNG renderer mirrors
#    the bus logo primitives from logo.svg; update server/og_image.py when
#    the logo changes.
if python3 -c "import PIL" 2>/dev/null; then
    python3 -m server.og_image --default "$OG_IMAGE_PNG"
    echo "✓ $OG_IMAGE_PNG"
else
    echo "⚠ Pillow not installed - keeping existing $OG_IMAGE_PNG"
fi

echo ""
echo "=== Generating previews ==="

mkdir -p previews

# 1. Favicon preview (copy generated favicon.svg)
cp public/favicon.svg previews/favicon.svg
echo "✓ previews/favicon.svg"

# 2. Static OG image previews
cp public/og-image.svg previews/og-image.svg
cp public/og-image.png previews/og-image.png
echo "✓ previews/og-image.svg"
echo "✓ previews/og-image.png"

# 3. Dynamic OG image preview (from running server, if available)
if curl -sf "http://localhost:8080/api/og-image?from=group_0&to=group_10&mode=short" -o previews/og-image-api.png 2>/dev/null; then
    echo "✓ previews/og-image-api.png"
else
    echo "⚠ Server not running - skipping dynamic OG preview (start server and run preview-logo.sh)"
fi

echo ""
echo "=== Done ==="
echo "Assets regenerated from $LOGO"
echo "  $FAVICON"
echo "  $OG_IMAGE"
echo "  $OG_IMAGE_PNG"
echo "Previews in previews/:"
ls -la previews/
echo ""
echo "Note: the SVG assets read logo.svg at runtime; the PNG renderer in"
echo "server/og_image.py mirrors the logo primitives, so regenerate after edits."
