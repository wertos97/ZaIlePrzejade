// Route finding and display logic

// Route colors for route lines
const ROUTE_COLORS = [
    '#e74c3c', '#3498db', '#9b59b6', '#f39c12', '#1abc9c',
    '#e67e22', '#9b59b6', '#34495e', '#16a085', '#c0392b',
];

// escapeHtml / createElementFromHtml are shared with app.js (loaded first).

// One in-flight /_app/find-route request at a time. A new search (or
// clearing the route) aborts the previous one, and a response is applied
// only when it belongs to the latest request — a slow pair must never
// overwrite a newer selection.
var routeFetchController = null;
var routeRequestSeq = 0;

function resetRouteLoading() {
    var loadingEl = document.getElementById('loading-indicator');
    if (loadingEl) {
        loadingEl.classList.add('hidden');
        var loadingText = loadingEl.querySelector('.loading-text');
        if (loadingText) loadingText.textContent = 'Szukam trasy...';
    }
    var loadingOverlay = document.getElementById('loading-overlay');
    if (loadingOverlay) loadingOverlay.classList.remove('show');
}

function cancelRouteFetch() {
    routeRequestSeq++;
    if (routeFetchController) {
        routeFetchController.abort();
        routeFetchController = null;
    }
    resetRouteLoading();
}

function delay(ms) {
    return new Promise(function(resolve) { setTimeout(resolve, ms); });
}

async function fetchWithRetry(url, maxRetries, updateText, signal) {
    // Retries on 429/503 (rate limit / peak shedding). The delays give the
    // search queue time to drain — a retry usually lands on a freshly
    // cached result instead of re-joining the queue.
    var delays = [0, 4000, 10000];
    for (var attempt = 1; attempt <= maxRetries; attempt++) {
        try {
            var response = await fetch(url, signal ? { signal: signal } : undefined);
            if ((response.status === 429 || response.status === 503) && attempt < maxRetries) {
                // Maintenance 503s are not transient — never retry those.
                if (response.status === 503) {
                    try {
                        var peek = await response.clone().json();
                        if (peek && peek.maintenance) return response;
                    } catch (e) { /* fall through to retry */ }
                }
                if (updateText) updateText('Ponawiam wyszukiwanie... (' + attempt + '/' + maxRetries + ')');
                await delay(delays[attempt]);
                continue;
            }
            return response;
        } catch (error) {
            if (error && error.name === 'AbortError') throw error;
            if (attempt < maxRetries) {
                if (updateText) updateText('Ponawiam wyszukiwanie... (' + attempt + '/' + maxRetries + ')');
                await delay(delays[attempt]);
                continue;
            }
            throw error;
        }
    }
}

// Format a duration in seconds as "X min" or "1 h 5 min"
function formatDuration(seconds) {
    if (!seconds || seconds <= 0 || !isFinite(seconds)) {
        return null;
    }
    const totalMinutes = Math.round(seconds / 60);
    if (totalMinutes < 60) {
        return `${totalMinutes} min`;
    }
    const hours = Math.floor(totalMinutes / 60);
    const minutes = totalMinutes % 60;
    if (minutes === 0) {
        return `${hours} h`;
    }
    return `${hours} h ${minutes} min`;
}

async function findRoute() {
    if (!state.fromStop || !state.toStop) {
        return;
    }

    // NOTE: no maintenance pre-check here on purpose (VPS-friendly) —
    // the server answers 503 + maintenance flag when regenerating,
    // handled below with a toast and a one-time banner resync.

    const routeKey = `${state.fromStop.id}_${state.toStop.id}`;
    state.currentRouteKey = routeKey;
    const requestSeq = ++routeRequestSeq;
    if (routeFetchController) {
        routeFetchController.abort();
        routeFetchController = null;
    }

    // Check if we have cached results for this route
    if (state.routeCache[routeKey]) {
        resetRouteLoading();
        const cached = state.routeCache[routeKey];
        const result = cached[state.routeMode];
        if (result) {
            renderRouteVariants(cached.cheap, cached.convenient, cached.short);
            displayRoute(result);
            updateURL();
            return;
        }
    }

    // Show loading indicator
    const isMobile = window.innerWidth <= 768;
    const loadingEl = document.getElementById('loading-indicator');
    const loadingOverlay = document.getElementById('loading-overlay');
    const loadingText = loadingEl ? loadingEl.querySelector('.loading-text') : null;

    // On mobile, only show full-screen overlay; on desktop show inline spinner
    if (isMobile && loadingOverlay) {
        loadingOverlay.classList.add('show');
    } else {
        loadingEl.classList.remove('hidden');
    }

    // Update loading text after 5 seconds for long searches
    var longSearchTimer = setTimeout(function() {
        if (loadingText) loadingText.textContent = 'Szukam trasy... to może potrwać do 30 sekund przy długich trasach';
    }, 5000);

    function updateLoadingText(text) {
        if (loadingText) loadingText.textContent = text;
    }

    var controller = null;
    try {
        const fromId = state.fromStop.id;
        const toId = state.toStop.id;

        const url = `/_app/find-route?from=${fromId}&to=${toId}`;
        controller = new AbortController();
        routeFetchController = controller;
        const response = await fetchWithRetry(url, 3, updateLoadingText, controller.signal);
        const result = await response.json();
        if (requestSeq !== routeRequestSeq) return;

        if (result.error) {
            if (result.maintenance) {
                pollMaintenance();
                showToast('Dane są obecnie aktualizowane. Spróbuj ponownie za chwilę.', 5000);
                return;
            }
            if (result.error.includes('przeciążony') || result.error.includes('pamięci')) {
                showToast(result.error, 6000, 'warning');
            } else {
                showToast(result.error + ' Kliknij trasę ponownie, aby spróbować.', 5000);
            }
            return;
        }

        // Cache all available variants from the response
        state.routeCache[routeKey] = {
            convenient: result.convenient,
            cheap: result.cheap,
            short: result.short,
        };

        // This is a new route - fit bounds on next draw
        state.shouldFitBounds = true;

        // Update route variant cards
        renderRouteVariants(result.cheap, result.convenient, result.short);

        // The requested mode timed out but another one computed:
        // show it instead of leaving the user with nothing — switch
        // to that mode (cached, no refetch) and say why. Only a fully
        // failed search (all modes null) ends with a timeout toast.
        const route = result[state.routeMode];
        if (!route) {
            const fallback = ['cheap', 'convenient', 'short'].find(function(m) {
                return !!result[m];
            });
            if (fallback) {
                const names = { cheap: 'tania', convenient: 'wygodna', short: 'najkrótsza' };
                showToast('Wariant "' + (names[state.routeMode] || state.routeMode)
                    + '" przekroczył czas wyszukiwania (30 s), pokazuję trasę "'
                    + names[fallback] + '".', 6000, 'warning');
                setRouteMode(fallback);
                return;
            }
            showToast('Przekroczono czas wyszukiwania trasy (30 s). '
                + 'Spróbuj ponownie za chwilę.', 6000, 'warning');
            return;
        }

        displayRoute(route);
        updateURL();
        // Resync once if we thought maintenance was on: a successful
        // search proves it ended (banner would otherwise linger).
        if (state.maintenance && state.maintenance.active) {
            pollMaintenance();
        }
    } catch (error) {
        if (error && error.name === 'AbortError') return;
        if (requestSeq !== routeRequestSeq) return;
        console.error('Route finding error:', error);
        showToast('Serwer chwilowo niedostępny. Spróbuj ponownie za chwilę.', 5000, 'error');
    } finally {
        clearTimeout(longSearchTimer);
        if (routeFetchController === controller) routeFetchController = null;
        if (requestSeq === routeRequestSeq) {
            resetRouteLoading();
        }
    }
}

function renderRouteVariants(cheapResult, convenientResult, shortResult) {
    const rides = (r) => (r.segments && r.segments.length)
        || ((r.transfers && r.transfers.length + 1) || 0);
    // Exact path identity: route, boarding stop and alighting stop per
    // segment plus every transfer stop. Route IDs alone would merge two
    // directions of the same line.
    const signature = (r) => {
        if (!r) return null;
        return JSON.stringify({
            segments: (r.segments || []).map(function(s){
                return [
                    s.route_id,
                    s.stops && s.stops.length ? s.stops[0] : null,
                    s.end_stop,
                ];
            }),
            transfers: (r.transfers || []).map(function(t){
                return [t.stop_id, t.from_route, t.to_route];
            }),
        });
    };
    const hasCheap = !!cheapResult && !cheapResult.error;
    const hasConvenient = !!convenientResult && !convenientResult.error;
    const hasShort = !!shortResult && !shortResult.error;
    const variants = [];

    const price = (r) => {
        if (r.cost_regular == null || r.cost_reduced == null) return '—';
        const n = (v) => v.toFixed(2).replace('.', ',');
        return n(r.cost_regular) + ' / ' + n(r.cost_reduced) + ' zł';
    };
    const meta = (r) => {
        const t = formatDuration(r.total_time) || '—';
        const n = rides(r) - 1;
        const tr = n <= 0 ? 'bez przesiadek'
            : (n === 1 ? '1 przesiadka' : n + ' przesiadki');
        return t + ' · ' + tr;
    };
    const add = (mode, result, label, modes) => {
        variants.push({
            mode: mode,
            modes: modes || [mode],
            result: result,
            label: label,
            badges: [],
        });
    };

    if (hasCheap) {
        add('cheap', cheapResult, 'Najtańsza');
    }
    if (hasConvenient) {
        if (!hasCheap) {
            add('convenient', convenientResult, 'Wygodna');
        } else if (signature(convenientResult) === signature(cheapResult)) {
            variants[0].modes.push('convenient');
            variants[0].badges.push('Najwygodniejsza');
        } else {
            add('convenient', convenientResult,
                rides(convenientResult) < rides(cheapResult)
                    ? 'Mniej przesiadek' : 'Alternatywna');
        }
    }
    if (hasShort) {
        const sig = signature(shortResult);
        const existing = variants.find(function(v){ return signature(v.result) === sig; });
        if (existing) {
            existing.modes.push('short');
            existing.badges.push('Najkrótsza');
        } else {
            add('short', shortResult, 'Najkrótsza');
        }
    }

    // A single card may claim all three only when all three results exist
    // and describe exactly the same path.
    if (variants.length === 1 && hasCheap && hasConvenient && hasShort) {
        variants[0].label = 'Trasa';
        variants[0].badges = ['Najtańsza', 'Najkrótsza', 'Najwygodniejsza'];
    }

    const selected = state.routeMode;
    const selector = document.getElementById('mode-selector');
    const cards = document.getElementById('variant-cards');
    const mobileCards = document.getElementById('mobile-variant-cards');
    selector.classList.toggle('hidden', variants.length === 0);

    const cardHtml = (v, mobile) => {
        const active = v.modes.indexOf(selected) >= 0 ? ' active' : '';
        const cls = mobile ? 'mobile-variant-card' : 'variant-card';
        const badges = v.badges.length
            ? '<span class="variant-badges">' + v.badges.map(function(b){
                return '<span class="variant-badge">' + escapeHtml(b) + '</span>';
            }).join('') + '</span>'
            : '';
        return '<button type="button" class="' + cls + active +
            '" data-mode="' + v.mode + '" data-modes="' + v.modes.join(' ') +
            '" aria-pressed="' + (v.modes.indexOf(selected) >= 0) + '">' +
            '<span class="variant-top"><span class="variant-name">' +
            escapeHtml(v.label) + '</span><span class="variant-price">' +
            escapeHtml(price(v.result)) + '</span></span>' +
            '<span class="variant-meta">' + escapeHtml(meta(v.result)) + '</span>' +
            badges +
            '</button>';
    };
    cards.innerHTML = variants.map(function(v){ return cardHtml(v, false); }).join('');
    mobileCards.innerHTML = variants.map(function(v){ return cardHtml(v, true); }).join('');
}

function resetModeChoices() {
    document.getElementById('variant-cards').innerHTML = '';
    document.getElementById('mobile-variant-cards').innerHTML = '';
    document.getElementById('mode-selector').classList.add('hidden');
}

function displayRoute(result) {
    state.hasRoute = true;
    state.routeLayer.clearLayers();

    // Collect stop group IDs on the route for hiding other stops
    state.routeGroupIds = new Set();
    if (result.path) {
        result.path.forEach(s => {
            if (s.group_id) state.routeGroupIds.add(s.group_id);
        });
    }

    drawRouteOnMap(result);
    displayResult(result);

    // Show right panel (desktop) or mobile result
    const isMobile = window.innerWidth <= 768;
    if (isMobile) {
        document.getElementById('right-panel').classList.add('hidden');
        document.querySelector('.main-content').classList.remove('with-result');
        document.getElementById('mobile-result').style.display = 'block';
        document.getElementById('mobile-result').classList.remove('hidden');
    } else {
        document.getElementById('right-panel').style.display = 'block';
        document.getElementById('right-panel').classList.remove('hidden');
        document.querySelector('.main-content').classList.add('with-result');
        document.getElementById('mobile-result').classList.add('hidden');
    }

    // Update marker visibility
    updateSelectedStops();

    // Fit bounds AFTER the panel is shown, so padding is correct
    if (state.shouldFitBounds && result.path && result.path.length > 0) {
        state.shouldFitBounds = false;
        const bounds = L.latLngBounds(result.path.map(s => [s.lat, s.lon]));
        // Delay fitBounds to allow DOM to update (panel rendering)
        setTimeout(function() {
            state.map.invalidateSize();
            if (isMobile) {
                const panelEl = document.getElementById('mobile-result');
                const panelHeight = panelEl.offsetHeight || Math.round(window.innerHeight * 0.5);
                state.map.fitBounds(bounds, {
                    paddingTopLeft: [20, 72],
                    paddingBottomRight: [20, panelHeight + 20],
                });
            } else {
                state.map.fitBounds(bounds, {
                    paddingTopLeft: [20, 20],
                    paddingBottomRight: [20, 20],
                });
            }
        }, 150);
    }
}

function drawRouteOnMap(result) {
    state.hasRoute = true;
    state.routeLayer.clearLayers();
    state.routeSegLayers = [];
    state.routeWalkLayers = [];
    const path = result.path || [];
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    // Collect stop group IDs on the route for hiding other stops
    state.routeGroupIds = new Set();
    if (result.path) {
        result.path.forEach(s => {
            if (s.group_id) state.routeGroupIds.add(s.group_id);
        });
    }

    // Build a lookup: stop_id -> [lat, lon] for all non-transfer stops.
    // The path list is deduplicated per stop group, so also merge the exact
    // peron positions carried by each segment.
    const coordLookup = {};
    const drawPoints = path.filter(s => !s.is_transfer);
    drawPoints.forEach(s => {
        if (s.stop_id) coordLookup[s.stop_id] = [s.lat, s.lon];
    });
    if (result.segments) {
        result.segments.forEach(seg => {
            if (seg.stop_positions) {
                Object.keys(seg.stop_positions).forEach(sid => {
                    if (!coordLookup[sid]) coordLookup[sid] = seg.stop_positions[sid];
                });
            }
        });
    }

    // Draw real-world geometry for each segment (ride) using its shape.
    // Fall back to straight lines between the segment's stops if no shape is available.
    let colorIndex = 0;

    if (result.segments && result.segments.length > 0) {
        result.segments.forEach((seg, segIndex) => {
            let points = [];

            if (seg.shape && Array.isArray(seg.shape) && seg.shape.length >= 2) {
                // Real geometry: shape is a list of [lat, lon] pairs
                points = seg.shape.map(pt => [pt[0], pt[1]]);
            } else if (seg.stops && seg.stops.length >= 2) {
                // Fallback: straight line through the stops that have coordinates
                seg.stops.forEach(sid => {
                    const coord = coordLookup[sid] || (result.path || []).find(p => p.stop_id === sid);
                    if (coord) points.push(coord);
                });
            }

            if (points.length >= 2) {
                // GTFS shapes may run opposite to the travel direction —
                // orient the geometry from the segment's first stop towards
                // its last stop, so the draw-in reveals the ride the way the
                // passenger actually travels it
                const sPos = seg.stop_positions || {};
                const stopsArr = seg.stops || [];
                const sFirst = stopsArr.length ? sPos[stopsArr[0]] : null;
                const sLast = stopsArr.length ? sPos[stopsArr[stopsArr.length - 1]] : null;
                if (sFirst && sLast) {
                    const d2 = (p, q) => (p[0]-q[0])*(p[0]-q[0]) + (p[1]-q[1])*(p[1]-q[1]);
                    if (d2(points[points.length - 1], sFirst) < d2(points[0], sFirst)) {
                        points.reverse();
                    }
                }
                const color = ROUTE_COLORS[colorIndex % ROUTE_COLORS.length];
                // white casing under the colored line — makes the route
                // stand out from the street grid
                const casing = L.polyline(points, {
                    color: '#ffffff', weight: 9, opacity: 0.95,
                    smoothFactor: 1, interactive: false, className: 'route-casing',
                }).addTo(state.routeLayer);
                const line = L.polyline(points, {
                    color: color, weight: 5, opacity: 0.95,
                    smoothFactor: 1, className: 'route-line',
                }).addTo(state.routeLayer);

                const entry = { casing: casing, line: line, points: points };
                if (!reduceMotion) {
                    // progressive draw-in: dash offset from the full path
                    // length down to 0, staggered per segment
                    const el = line.getElement();
                    if (el && el.getTotalLength) {
                        try {
                            const len = el.getTotalLength();
                            el.style.strokeDasharray = len;
                            el.style.strokeDashoffset = len;
                            el.classList.add('route-line-anim');
                            const delay = Math.min(segIndex * 0.4, 2.0);
                            el.style.animationDelay = delay + 's';
                            setTimeout(function() {
                                el.style.strokeDasharray = '';
                                el.style.strokeDashoffset = '';
                                el.classList.remove('route-line-anim');
                            }, (delay + 1.2) * 1000);
                        } catch (e) { /* drawing aid only — ignore */ }
                    }
                }
                line.on('mouseover', function() { highlightRouteSegment(segIndex); });
                line.on('mouseout', function() { highlightRouteSegment(null); });
                line.on('click', function() { flyToSegment(segIndex); });
                state.routeSegLayers[segIndex] = entry;
                colorIndex++;
            }
        });

        // walking transfers between consecutive rides: dashed gray hop +
        // a pulsing marker at the alighting platform
        const segs = result.segments;
        for (let i = 0; i < segs.length - 1; i++) {
            const a = segEndpointCoords(segs[i], 'last', coordLookup);
            const b = segEndpointCoords(segs[i + 1], 'first', coordLookup);
            if (!a || !b) continue;
            if (a[0] === b[0] && a[1] === b[1]) continue;
            const walk = L.polyline([a, b], {
                color: '#666666', weight: 3, opacity: 0.95,
                dashArray: '2 7', interactive: false, className: 'route-walk',
            }).addTo(state.routeLayer);
            state.routeWalkLayers[i] = walk;
            const transfer = L.circleMarker(a, {
                radius: 6, color: '#ffffff', weight: 2,
                fillColor: '#f39c12', fillOpacity: 1, interactive: false,
                className: 'route-transfer-anim',
            }).addTo(state.routeLayer);
            if (!reduceMotion) {
                const wEl = walk.getElement();
                if (wEl) {
                    wEl.classList.add('route-walk-anim');
                    wEl.style.animationDelay = (Math.min(i * 0.4, 2.0) + 0.35) + 's';
                    setTimeout(function() { wEl.classList.remove('route-walk-anim'); },
                               (Math.min(i * 0.4, 2.0) + 1.0) * 1000);
                }
                const tEl = transfer.getElement();
                if (tEl) {
                    tEl.classList.add('route-transfer-anim');
                    tEl.style.animationDelay = (Math.min(i * 0.4, 2.0) + 0.5) + 's';
                }
            }
        }
    }

    // Draw stop markers on route — these are the REAL peron positions,
    // interactive and clickable (select as start/end).
    path.forEach((stop, index) => {
        let markerColor = '#3498db';
        let markerRadius = 5;

        if (index === 0) {
            markerColor = '#27ae60';
            markerRadius = 8;
        } else if (index === path.length - 1) {
            markerColor = '#e74c3c';
            markerRadius = 8;
        } else if (stop.is_transfer) {
            markerColor = '#f39c12';
            markerRadius = 7;
        }

        const marker = L.circleMarker([stop.lat, stop.lon], {
            radius: markerRadius,
            fillColor: markerColor,
            color: '#fff',
            weight: 2,
            fillOpacity: 1,
            interactive: true,
        }).addTo(state.routeLayer);

        // The peron on the route is clickable — same stop-group popup as the
        // overview dots (the averaged overview dot is hidden for this group).
        const groupObj = state.stopGroups.find(g => g.id === stop.group_id);
        if (groupObj) {
            marker.on('click', function(e) {
                showCustomPopup(groupObj, e);
            });
        }
    });

    // Draw price/distance labels at the END of each segment (ride)
    if (result.segments && result.segments.length > 0) {
        result.segments.forEach((seg, segIndex) => {
            if (!seg.stops || seg.stops.length < 2) return;
            const lastId = seg.stops[seg.stops.length - 1];
            const lastCoord = coordLookup[lastId];
            if (!lastCoord) return;

            const distKm = (seg.billed_distance ?? seg.distance)
                ? (seg.billed_distance ?? seg.distance).toFixed(1) : '0.0';
            const costText = seg.cost_regular !== undefined ? `${seg.cost_regular.toFixed(2)} zł` : '? zł';

            const icon = L.divIcon({
                className: 'segment-label',
                html: `<div class="segment-label-box">
                    <span class="segment-label-cost">${costText}</span>
                    <span class="segment-label-dist">${distKm} km A→B</span>
                </div>`,
                // Auto-size to content; CSS uses width:max-content
                iconSize: [0, 0],
                iconAnchor: [0, 0],
            });

            const labelMarker = L.marker([lastCoord[0], lastCoord[1]], { icon: icon, interactive: false }).addTo(state.routeLayer);
            if (state.routeSegLayers[segIndex]) {
                state.routeSegLayers[segIndex].label = labelMarker;
            }
        });
    }
}

function segEndpointCoords(seg, which, coordLookup) {
    const stops = seg.stops || [];
    if (!stops.length) return null;
    const sid = which === 'first' ? stops[0] : stops[stops.length - 1];
    if (seg.stop_positions && seg.stop_positions[sid]) return seg.stop_positions[sid];
    return coordLookup[sid] || null;
}

function highlightRouteSegment(idx) {
    (state.routeSegLayers || []).forEach((entry, i) => {
        if (!entry) return;
        const active = idx !== null && i === idx;
        const dim = idx !== null && i !== idx;
        // class-based (not setStyle) — CSS transitions animate class-driven
        // opacity/stroke-width changes; attribute changes do not animate
        entry.line.getElement().classList.toggle('route-active', active);
        entry.line.getElement().classList.toggle('route-dim', dim);
        entry.casing.getElement().classList.toggle('route-active', active);
        entry.casing.getElement().classList.toggle('route-dim', dim);
        if (entry.label && entry.label.getElement()) {
            entry.label.getElement().classList.toggle('route-dim', dim);
        }
    });
    (state.routeWalkLayers || []).forEach((walk, i) => {
        if (!walk) return;
        walk.getElement().classList.toggle('route-dim', idx !== null && i !== idx);
    });
    document.querySelectorAll('.route-step[data-seg-index]').forEach(el => {
        el.classList.toggle('step-hover', idx !== null && Number(el.dataset.segIndex) === idx);
    });
}

function highlightRouteWalk(idx) {
    (state.routeWalkLayers || []).forEach((walk, i) => {
        if (!walk) return;
        walk.getElement().classList.toggle('route-active', idx !== null && i === idx);
        walk.getElement().classList.toggle('route-dim', idx !== null && i !== idx);
    });
    document.querySelectorAll('.route-step[data-walk-index]').forEach(el => {
        el.classList.toggle('step-hover', idx !== null && Number(el.dataset.walkIndex) === idx);
    });
}

function flyToSegment(idx) {
    const entry = (state.routeSegLayers || [])[idx];
    if (!entry || !entry.points || !entry.points.length || !state.map) return;

    // Mobile: tap na krok zwija rozpakowany panel wyników, żeby segment był
    // widoczny na mapie, i rezerwuje dolny padding pod zwinięty panel.
    const isMobile = window.innerWidth <= 768;
    if (isMobile) {
        const panel = document.getElementById('mobile-result');
        if (panel && panel.classList.contains('expanded')) {
            panel.classList.remove('expanded');
            setTimeout(function() { state.map.invalidateSize(); }, 450);
        }
    }
    const padTL = isMobile ? [20, 90] : [60, 80];
    const padBR = isMobile ? [20, Math.round(window.innerHeight * 0.45)] : [60, 60];
    const options = { paddingTopLeft: padTL, paddingBottomRight: padBR };

    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
        state.map.fitBounds(L.latLngBounds(entry.points), options);
    } else {
        state.map.flyToBounds(L.latLngBounds(entry.points),
                              Object.assign({ duration: 0.7 }, options));
    }
}

function bindStepMapInterplay() {
    document.querySelectorAll('.route-step[data-seg-index]').forEach(el => {
        const idx = Number(el.dataset.segIndex);
        el.addEventListener('mouseenter', function() { highlightRouteSegment(idx); });
        el.addEventListener('mouseleave', function() { highlightRouteSegment(null); });
        el.addEventListener('click', function() { flyToSegment(idx); });
    });
    document.querySelectorAll('.route-step[data-walk-index]').forEach(el => {
        const idx = Number(el.dataset.walkIndex);
        el.addEventListener('mouseenter', function() { highlightRouteWalk(idx); });
        el.addEventListener('mouseleave', function() { highlightRouteWalk(null); });
    });
}

function displayResult(result) {
    const billedDistance = result.total_billed_distance ?? result.total_distance;
    document.getElementById('result-distance').textContent =
        `${result.total_distance.toFixed(2)} km`;
    document.getElementById('result-billed-distance').textContent =
        `${billedDistance.toFixed(2)} km`;
    const totalTimeText = formatDuration(result.total_time);
    const timeEl = document.getElementById('result-time');
    if (timeEl) {
        timeEl.textContent = totalTimeText || '';
    }
    // Official first-phase fare: each ride is a separate ticket.
    const farePair = (reg, red) =>
        (reg != null && red != null)
            ? `${reg.toFixed(2)} zł / ${red.toFixed(2)} zł` : '––';
    const fareA = farePair(result.cost_regular, result.cost_reduced);
    document.getElementById('result-fare').textContent = fareA;

    document.getElementById('mobile-result-distance').textContent =
        `${result.total_distance.toFixed(2)} km`;
    document.getElementById('mobile-result-billed-distance').textContent =
        `${billedDistance.toFixed(2)} km`;
    const mobileTimeEl = document.getElementById('mobile-result-time');
    if (mobileTimeEl) {
        mobileTimeEl.textContent = totalTimeText || '';
    }
    document.getElementById('mobile-result-fare').textContent = fareA;

    const transferCount = result.transfers ? result.transfers.length : 0;
    const transferText = transferCount > 0 ? `${transferCount} przesiadka(e/k)` : 'Bez przesiadek';
    document.getElementById('result-transfers').textContent = transferText;
    document.getElementById('mobile-result-transfers').textContent = transferText;

    // Use safe DOM manipulation instead of innerHTML
    const stepsHtml = buildStepsHtml(result);
    const desktopSteps = document.getElementById('route-steps');
    const mobileSteps = document.getElementById('mobile-route-steps');
    
    if (desktopSteps) {
        desktopSteps.innerHTML = '';
        desktopSteps.appendChild(createElementFromHtml(stepsHtml));
    }
    if (mobileSteps) {
        mobileSteps.innerHTML = '';
        mobileSteps.appendChild(createElementFromHtml(stepsHtml));
    }

    bindStepMapInterplay();
}

function buildStepsHtml(result) {
    const stopNameLookup = {};
    if (result.path) {
        result.path.forEach(s => {
            stopNameLookup[s.stop_id] = s.name;
        });
    }

    let html = '';

    if (result.segments && result.segments.length > 0) {
        result.segments.forEach((segment, index) => {
            const route = getRouteInfo(segment.route_id);
            const firstStopName = segment.first_stop_name || stopNameLookup[segment.stops[0]] || segment.stops[0];
            const lastStopName = segment.last_stop_name || stopNameLookup[segment.stops[segment.stops.length - 1]] || segment.stops[segment.stops.length - 1];
            const modeIcon = segment.mode === 'tram' ? '🚊' : segment.mode === 'bus' ? '🚌' : '🚍';
            let routeNames = [];
            if (segment.all_routes && segment.all_routes.length > 0) {
                routeNames = segment.all_routes.map(rid => {
                    const r = getRouteInfo(rid);
                    return r ? r.short_name : rid;
                });
            } else if (route) {
                routeNames = [route.short_name];
            } else {
                routeNames = [segment.route_id];
            }
            const routeLabel = routeNames.join(', ');

            const segCost = segment.cost_regular !== undefined ? segment.cost_regular.toFixed(2) : '?';
            const segTime = formatDuration(segment.time);
            const segTimeText = segTime ? ` · ${segTime}` : '';
            const billedKm = segment.billed_distance ?? segment.distance;
            html += `
                <div class="route-step" data-seg-index="${index}">
                    <div class="step-header">
                        <span class="step-title">${modeIcon} Przejazd</span>
                        <span class="step-distance">${billedKm.toFixed(2)} km A→B${segTimeText} · ${segCost} zł</span>
                    </div>
                    <div class="step-routes">Linie: ${escapeHtml(routeLabel)}</div>
                    <div class="step-detail">
                        ${escapeHtml(firstStopName)} → ${escapeHtml(lastStopName)}
                    </div>
                    <div class="step-detail" style="margin-top: 2px; color: #666;">
                        ${segment.stops.length} przystanków · trasa ${(segment.distance ?? 0).toFixed(2)} km
                    </div>
                </div>
            `;
            
            if (result.transfers && index < result.transfers.length) {
                const transfer = result.transfers[index];
                const transferStopName = transfer.stop_name || stopNameLookup[transfer.stop_id] || transfer.stop_id;
                const fromRoute = getRouteInfo(transfer.from_route);
                const toRoute = getRouteInfo(transfer.to_route);
                html += `
                    <div class="route-step transfer" data-walk-index="${index}">
                        <div class="step-header">
                            <span class="step-title">🔄 Przesiadka</span>
                        </div>
                        <div class="step-detail" style="font-weight: 500; margin-bottom: 2px;">
                            <strong>${escapeHtml(transferStopName)}</strong>
                        </div>
                        <div class="step-detail" style="color: #888;">
                            ${fromRoute ? `linia ${fromRoute.short_name}` : '?'} → ${toRoute ? `linia ${toRoute.short_name}` : '?'}
                        </div>
                    </div>
                `;
            }
        });
    }

    // Share button at the end of the route steps (mobile)
    html += `
        <button class="btn btn-share-mobile" id="btn-share-mobile" aria-label="Udostępnij trasę">🔗 Udostępnij</button>
    `;

    return html;
}

async function loadRouteInfo() {
    try {
        const response = await fetch('/_app/routes');
        const routes = await response.json();
        state.routes = {};
        routes.forEach(r => {
            state.routes[r.route_id] = r;
        });
    } catch (error) {
        console.error('Error loading routes:', error);
    }
}

function getRouteInfo(routeId) {
    if (state.routes && state.routes[routeId]) {
        const route = state.routes[routeId];
        return {
            short_name: route.short_name,
            mode: route.mode,
        };
    }
    return null;
}