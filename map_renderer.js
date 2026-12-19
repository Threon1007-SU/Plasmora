/* Plasmora plasmid map renderer (U1): linear + circular, directional arrows,
 * cross-origin arcs, staggered non-overlapping labels, >100-segment expansion,
 * and coordinate/search highlight support.
 */
(function (root) {
  const MAP_TYPE_COLORS = {
    CDS: '#e4b863',
    promoter: '#80a9d2',
    rep_origin: '#7cb79f',
    enhancer: '#c899ba',
    terminator: '#91a9c4',
    polyA_signal: '#c8a477',
    regulatory: '#be9564',
    intron: '#8c99aa',
    primer_bind: '#83bab7',
    protein_bind: '#c18b77',
  };

  const DEFAULT_SEGMENT_LIMIT = 100;

  function escHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  function featureColor(feature) {
    return MAP_TYPE_COLORS[feature?.type] || 'var(--accent, #e4b863)';
  }

  function collectDrawableSegments(plasmid) {
    const len = Number(plasmid?.length) || 0;
    if (len <= 0) return [];
    const circular = Boolean(plasmid?.circular);
    const items = [];
    const features = Array.isArray(plasmid?.features) ? plasmid.features : [];
    for (let i = 0; i < features.length; i++) {
      const f = features[i];
      const segs = Array.isArray(f?.segments) ? f.segments : [];
      for (let sIdx = 0; sIdx < segs.length; sIdx++) {
        const seg = segs[sIdx];
        if (!Array.isArray(seg) || seg.length < 2) continue;
        let start = Number(seg[0]);
        let end = Number(seg[1]);
        if (!(start >= 1 && start <= len && end >= 1 && end <= len)) continue;
        let wraps = false;
        if (start > end) {
          if (circular) {
            wraps = true;
          } else {
            const tmp = start;
            start = end;
            end = tmp;
          }
        }
        const span = wraps ? (len - start + 1 + end) : (end - start + 1);
        items.push({
          f,
          i,
          segIndex: sIdx,
          start,
          end,
          wraps,
          span,
          direction: Number(f?.direction || 0),
        });
      }
    }
    return items;
  }

  function selectSegments(allSegments, options = {}) {
    const limit = options.showAll ? allSegments.length : (options.maxSegments ?? DEFAULT_SEGMENT_LIMIT);
    const activeFeature = options.activeFeature ?? null;
    const matchedSet = options.matchedFeatureIndices instanceof Set
      ? options.matchedFeatureIndices
      : new Set(options.matchedFeatureIndices || []);

    const selected = [];
    const includedKeys = new Set();
    const keyOf = item => `${item.i}:${item.segIndex}`;

    for (let k = 0; k < Math.min(allSegments.length, limit); k++) {
      selected.push(allSegments[k]);
      includedKeys.add(keyOf(allSegments[k]));
    }

    // Ensure active feature and search-matched features beyond the cap (e.g. #101+)
    // are ALWAYS drawn and highlighted on the map.
    let extraCount = 0;
    for (let k = limit; k < allSegments.length; k++) {
      const item = allSegments[k];
      if (item.i === activeFeature || matchedSet.has(item.i)) {
        const key = keyOf(item);
        if (!includedKeys.has(key)) {
          selected.push({ ...item, forcedVisible: true });
          includedKeys.add(key);
          extraCount++;
        }
      }
    }

    return {
      drawn: selected,
      total: allSegments.length,
      limit,
      extraCount,
      isLimited: !options.showAll && allSegments.length > limit && selected.length < allSegments.length,
    };
  }

  function formatBpTick(bp) {
    if (bp >= 1000 && bp % 1000 === 0) return `${bp / 1000}k`;
    return bp.toLocaleString();
  }

  function truncateLabel(name, maxChars = 16) {
    const text = String(name || '');
    return text.length > maxChars ? text.slice(0, maxChars - 1) + '…' : text;
  }

  // ---------------------------------------------------------------------------
  // Linear Map Renderer
  // ---------------------------------------------------------------------------
  function renderLinearMap(plasmid, sel, options = {}) {
    const len = Math.max(1, Number(plasmid.length) || 1);
    const activeFeature = options.activeFeature ?? null;
    const matchedSet = options.matchedFeatureIndices instanceof Set
      ? options.matchedFeatureIndices
      : new Set(options.matchedFeatureIndices || []);
    const hasFilter = matchedSet.size > 0 && Boolean(options.featureQuery);
    const highlightRange = options.highlightRange || null;

    const width = 560;
    const padL = 44;
    const padR = 44;
    const trackW = width - padL - padR;
    const xOf = pos => padL + ((Math.max(1, Math.min(len, pos)) - 1) / Math.max(1, len - 1 || 1)) * trackW;

    // Pack segments into non-overlapping horizontal tracks (limit to 8 tracks max for readability)
    const maxTracks = 8;
    const trackEnds = [];
    const placed = [];
    const sorted = [...sel.drawn].sort((a, b) => a.start - b.start || b.span - a.span);

    for (const item of sorted) {
      const x1 = xOf(item.start);
      let x2 = xOf(item.end);
      if (x2 - x1 < 6) x2 = Math.min(width - padR, x1 + 6);
      let assigned = -1;
      for (let t = 0; t < trackEnds.length; t++) {
        if (x1 >= trackEnds[t] + 4) {
          assigned = t;
          trackEnds[t] = x2;
          break;
        }
      }
      if (assigned === -1) {
        if (trackEnds.length < maxTracks) {
          assigned = trackEnds.length;
          trackEnds.push(x2);
        } else {
          // Reuse track with earliest end
          let bestT = 0;
          for (let t = 1; t < trackEnds.length; t++) {
            if (trackEnds[t] < trackEnds[bestT]) bestT = t;
          }
          assigned = bestT;
          trackEnds[bestT] = Math.max(trackEnds[bestT], x2);
        }
      }
      placed.push({ ...item, x1, x2, track: assigned });
    }

    const trackCount = Math.max(1, trackEnds.length);
    const labelBandH = placed.length ? 46 : 8;
    const trackH = 18;
    const backboneY = labelBandH + trackCount * trackH + 18;
    const svgHeight = backboneY + 56;

    // Select non-overlapping staggered labels (prioritize active & matched, then largest)
    const labelCandidates = [...placed].sort((a, b) => {
      const score = x => (x.i === activeFeature ? 4 : 0) + (matchedSet.has(x.i) ? 2 : 0);
      return score(b) - score(a) || b.span - a.span;
    });
    const labelRows = [[], []]; // 2 staggered rows
    const drawnLabels = [];
    const seenFeatureLabel = new Set();
    for (const item of labelCandidates) {
      if (drawnLabels.length >= 14) break;
      if (seenFeatureLabel.has(item.i)) continue;
      const text = truncateLabel(item.f.name, 15);
      const estW = Math.max(36, text.length * 7.2 + 8);
      const midX = (item.x1 + item.x2) / 2;
      const lx1 = Math.max(10, Math.min(width - estW - 10, midX - estW / 2));
      const lx2 = lx1 + estW;
      let chosenRow = -1;
      for (let r = 0; r < labelRows.length; r++) {
        if (!labelRows[r].some(([a, b]) => !(lx2 + 6 < a || lx1 - 6 > b))) {
          chosenRow = r;
          labelRows[r].push([lx1, lx2]);
          break;
        }
      }
      if (chosenRow !== -1) {
        seenFeatureLabel.add(item.i);
        const ly = 15 + chosenRow * 17;
        const barY = backboneY - 14 - item.track * trackH;
        drawnLabels.push(
          `<line class="map-leader" x1="${midX.toFixed(1)}" y1="${(ly + 3).toFixed(1)}" x2="${midX.toFixed(1)}" y2="${(barY - 5).toFixed(1)}"/>` +
          `<text class="map-feat-label ${item.i === activeFeature ? 'is-active' : ''}" x="${(lx1 + estW / 2).toFixed(1)}" y="${ly.toFixed(1)}" data-feature="${item.i}">${escHtml(text)}</text>`
        );
      }
    }

    // Build directional arrow polygons for each feature bar
    const shapes = placed.map(item => {
      const cy = backboneY - 14 - item.track * trackH;
      const halfH = 5.5;
      const w = Math.max(6, item.x2 - item.x1);
      const tip = Math.min(8, w * 0.45);
      let points;
      if (item.direction === 1) {
        points = `${item.x1.toFixed(1)},${(cy - halfH).toFixed(1)} ${(item.x2 - tip).toFixed(1)},${(cy - halfH).toFixed(1)} ${item.x2.toFixed(1)},${cy.toFixed(1)} ${(item.x2 - tip).toFixed(1)},${(cy + halfH).toFixed(1)} ${item.x1.toFixed(1)},${(cy + halfH).toFixed(1)}`;
      } else if (item.direction === 2) {
        points = `${item.x1.toFixed(1)},${cy.toFixed(1)} ${(item.x1 + tip).toFixed(1)},${(cy - halfH).toFixed(1)} ${item.x2.toFixed(1)},${(cy - halfH).toFixed(1)} ${item.x2.toFixed(1)},${(cy + halfH).toFixed(1)} ${(item.x1 + tip).toFixed(1)},${(cy + halfH).toFixed(1)}`;
      } else {
        points = `${item.x1.toFixed(1)},${(cy - halfH).toFixed(1)} ${item.x2.toFixed(1)},${(cy - halfH).toFixed(1)} ${item.x2.toFixed(1)},${(cy + halfH).toFixed(1)} ${item.x1.toFixed(1)},${(cy + halfH).toFixed(1)}`;
      }
      const isAct = item.i === activeFeature;
      const isMatch = matchedSet.has(item.i);
      const dim = hasFilter && !isMatch && !isAct ? ' is-dimmed' : '';
      const cls = `feature-linear${isAct ? ' is-active' : ''}${isMatch ? ' is-matched' : ''}${dim}`;
      return `<polygon class="${cls}" data-feature="${item.i}" data-feature-name="${escHtml(item.f.name)}" data-feature-range="${item.start}–${item.end} bp" points="${points}" fill="${featureColor(item.f)}" style="fill:${featureColor(item.f)}"/>`;
    }).join('');

    // Scale ticks along linear backbone
    const tickCount = 5;
    const ticks = [];
    for (let t = 0; t <= tickCount; t++) {
      const pos = t === 0 ? 1 : (t === tickCount ? len : Math.round(1 + (t / tickCount) * (len - 1)));
      const tx = xOf(pos);
      ticks.push(
        `<line class="map-tick" x1="${tx.toFixed(1)}" y1="${backboneY}" x2="${tx.toFixed(1)}" y2="${backboneY + 7}"/>` +
        `<text class="map-tick-label" x="${tx.toFixed(1)}" y="${backboneY + 20}">${t === 0 ? '1 bp' : (t === tickCount ? len.toLocaleString() + ' bp' : formatBpTick(pos))}</text>`
      );
    }

    // Coordinate jump/search highlight band
    let highlightMarkup = '';
    if (highlightRange && highlightRange.start >= 1 && highlightRange.end >= 1) {
      const hs = Math.min(highlightRange.start, highlightRange.end);
      const he = Math.max(highlightRange.start, highlightRange.end);
      const hx1 = xOf(hs);
      const hx2 = Math.max(hx1 + 4, xOf(he));
      const hMid = (hx1 + hx2) / 2;
      const hLabel = highlightRange.label || `${hs.toLocaleString()}–${he.toLocaleString()} bp`;
      highlightMarkup =
        `<rect class="map-highlight-band" x="${hx1.toFixed(1)}" y="${(backboneY - trackCount * trackH - 18).toFixed(1)}" width="${(hx2 - hx1).toFixed(1)}" height="${(trackCount * trackH + 26).toFixed(1)}" rx="3"/>` +
        `<text class="map-highlight-label" x="${Math.max(60, Math.min(width - 60, hMid)).toFixed(1)}" y="${backboneY + 38}">${escHtml(hLabel)}</text>`;
    }

    const emptyNotice = sel.total === 0
      ? `<text class="map-empty-note" x="${(width / 2).toFixed(1)}" y="${(backboneY - 14).toFixed(1)}">此线性序列无 Feature 注释</text>`
      : '';

    const svg =
      `<svg class="map-svg map-svg-linear" viewBox="0 0 ${width} ${svgHeight}" role="img" aria-label="线性 DNA 质粒 feature 图谱">` +
      highlightMarkup +
      `<line class="map-linear-backbone" x1="${padL}" y1="${backboneY}" x2="${width - padR}" y2="${backboneY}"/>` +
      `<line class="map-linear-endcap" x1="${padL}" y1="${backboneY - 8}" x2="${padL}" y2="${backboneY + 8}"/>` +
      `<line class="map-linear-endcap" x1="${width - padR}" y1="${backboneY - 8}" x2="${width - padR}" y2="${backboneY + 8}"/>` +
      `<text class="map-endpoint-tag" x="${padL - 10}" y="${backboneY + 4}" text-anchor="end">5′</text>` +
      `<text class="map-endpoint-tag" x="${width - padR + 10}" y="${backboneY + 4}" text-anchor="start">3′</text>` +
      ticks.join('') +
      drawnLabels.join('') +
      shapes +
      emptyNotice +
      `<text class="map-linear-badge" x="${(width / 2).toFixed(1)}" y="${(svgHeight - 6).toFixed(1)}">${len.toLocaleString()} bp · LINEAR</text>` +
      `</svg>`;

    return wrapMapMarkup(svg, plasmid, sel, options);
  }

  // ---------------------------------------------------------------------------
  // Circular Map Renderer
  // ---------------------------------------------------------------------------
  function polarPoint(cx, cy, r, pos, len) {
    const angle = -Math.PI / 2 + ((pos - 1) / len) * Math.PI * 2;
    return [cx + r * Math.cos(angle), cy + r * Math.sin(angle), angle];
  }

  function arcPathCircular(cx, cy, r, start, end, len) {
    let s = start;
    let e = end;
    if (e < s) e += len;
    const span = e - s;
    if (span <= 0) {
      e = s + Math.max(1, len * 0.005);
    } else if (span >= len) {
      // Nearly full circle (avoid degenerate 360-deg arc collapsing to a point)
      e = s + len * 0.996;
    }
    const [x1, y1] = polarPoint(cx, cy, r, s, len);
    const [x2, y2] = polarPoint(cx, cy, r, e, len);
    const large = (e - s) > len / 2 ? 1 : 0;
    return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
  }

  function arrowHeadCircular(cx, cy, r, pos, len, clockwise) {
    const [tipX, tipY, angle] = polarPoint(cx, cy, r, pos, len);
    const tangent = clockwise ? angle + Math.PI / 2 : angle - Math.PI / 2;
    const backLen = 7.5;
    const wing = 4.5;
    const bx = tipX - backLen * Math.cos(tangent);
    const by = tipY - backLen * Math.sin(tangent);
    const nx = -Math.sin(tangent);
    const ny = Math.cos(tangent);
    const p1x = bx + wing * nx;
    const p1y = by + wing * ny;
    const p2x = bx - wing * nx;
    const p2y = by - wing * ny;
    return `${tipX.toFixed(1)},${tipY.toFixed(1)} ${p1x.toFixed(1)},${p1y.toFixed(1)} ${p2x.toFixed(1)},${p2y.toFixed(1)}`;
  }

  function renderCircularMap(plasmid, sel, options = {}) {
    const len = Math.max(1, Number(plasmid.length) || 1);
    const activeFeature = options.activeFeature ?? null;
    const matchedSet = options.matchedFeatureIndices instanceof Set
      ? options.matchedFeatureIndices
      : new Set(options.matchedFeatureIndices || []);
    const hasFilter = matchedSet.size > 0 && Boolean(options.featureQuery);
    const highlightRange = options.highlightRange || null;

    const width = 460;
    const height = 370;
    const cx = width / 2;
    const cy = height / 2;
    const ringR = 114;

    // Assign radial tracks using angular interval packing to reduce collisions
    const trackRadii = [92, 103, 114, 125, 136];
    const trackOccupancies = trackRadii.map(() => []);
    const placed = [];

    function intervalsOverlap(a1, a2, b1, b2) {
      return !(a2 < b1 || a1 > b2);
    }

    for (const item of sel.drawn) {
      const spans = item.wraps
        ? [[item.start, len], [1, item.end]]
        : [[item.start, item.end]];
      let chosen = -1;
      for (let t = 0; t < trackRadii.length; t++) {
        const occ = trackOccupancies[t];
        const collides = spans.some(([s, e]) => occ.some(([os, oe]) => intervalsOverlap(s, e, os, oe)));
        if (!collides) {
          chosen = t;
          spans.forEach(sp => occ.push(sp));
          break;
        }
      }
      if (chosen === -1) chosen = item.i % trackRadii.length;
      placed.push({ ...item, r: trackRadii[chosen] });
    }

    const paths = placed.map(item => {
      const isAct = item.i === activeFeature;
      const isMatch = matchedSet.has(item.i);
      const dim = hasFilter && !isMatch && !isAct ? ' is-dimmed' : '';
      const cls = `feature-arc${isAct ? ' is-active' : ''}${isMatch ? ' is-matched' : ''}${dim}`;
      const col = featureColor(item.f);
      const d = arcPathCircular(cx, cy, item.r, item.start, item.end, len);
      let arrow = '';
      if (item.direction === 1 || item.direction === 2) {
        const cw = item.direction === 1;
        const tipPos = cw ? item.end : item.start;
        arrow = `<polygon class="feature-arrow${dim}" points="${arrowHeadCircular(cx, cy, item.r, tipPos, len, cw)}" fill="${col}"/>`;
      }
      return (
        `<g class="feature-group" data-feature="${item.i}" data-feature-name="${escHtml(item.f.name)}" data-feature-range="${item.start}–${item.end} bp${item.wraps ? ' (跨起点)' : ''}" data-wraps-origin="${item.wraps}">` +
        `<path class="${cls}" data-feature="${item.i}" data-feature-name="${escHtml(item.f.name)}" d="${d}" stroke="${col}"/>` +
        arrow +
        `</g>`
      );
    }).join('');

    // Quarter scale ticks (12, 3, 6, 9 o'clock)
    const tickMarks = [1, Math.round(len * 0.25), Math.round(len * 0.5), Math.round(len * 0.75)];
    const tickSvg = tickMarks.map((pos, idx) => {
      const [ix, iy] = polarPoint(cx, cy, ringR - 18, pos, len);
      const [ox, oy] = polarPoint(cx, cy, ringR - 13, pos, len);
      const [lx, ly] = polarPoint(cx, cy, ringR - 29, pos, len);
      const label = idx === 0 ? '1' : formatBpTick(pos);
      return `<line class="map-tick" x1="${ix.toFixed(1)}" y1="${iy.toFixed(1)}" x2="${ox.toFixed(1)}" y2="${oy.toFixed(1)}"/>` +
        `<text class="map-tick-label" x="${lx.toFixed(1)}" y="${(ly + 3).toFixed(1)}">${label}</text>`;
    }).join('');

    // Staggered non-overlapping callout labels on left & right sides
    const leftLabels = [];
    const rightLabels = [];
    const seenLabelFeat = new Set();
    const labelCandidates = [...placed].sort((a, b) => {
      const score = x => (x.i === activeFeature ? 4 : 0) + (matchedSet.has(x.i) ? 2 : 0);
      return score(b) - score(a) || b.span - a.span;
    });

    for (const item of labelCandidates) {
      if (leftLabels.length >= 7 && rightLabels.length >= 7) break;
      if (seenLabelFeat.has(item.i)) continue;
      const midPos = item.wraps
        ? (((item.start - 1) + item.span / 2) % len) + 1
        : (item.start + item.end) / 2;
      const [ax, ay, angle] = polarPoint(cx, cy, item.r + 5, midPos, len);
      const [bx, by] = polarPoint(cx, cy, 149, midPos, len);
      const isLeft = Math.cos(angle) < 0;
      const isPriority = item.i === activeFeature || matchedSet.has(item.i);
      if (isLeft && leftLabels.length >= 7 && !isPriority) continue;
      if (!isLeft && rightLabels.length >= 7 && !isPriority) continue;
      seenLabelFeat.add(item.i);
      const entry = { item, ax, ay, bx, by, y: by };
      if (isLeft) leftLabels.push(entry);
      else rightLabels.push(entry);
    }

    function layoutSide(entries, side) {
      entries.sort((a, b) => a.y - b.y);
      const minGap = 16;
      const minY = 20;
      const maxY = height - 18;
      for (let i = 1; i < entries.length; i++) {
        if (entries[i].y < entries[i - 1].y + minGap) {
          entries[i].y = entries[i - 1].y + minGap;
        }
      }
      if (entries.length && entries[entries.length - 1].y > maxY) {
        entries[entries.length - 1].y = maxY;
        for (let i = entries.length - 2; i >= 0; i--) {
          if (entries[i].y > entries[i + 1].y - minGap) {
            entries[i].y = entries[i + 1].y - minGap;
          }
        }
      }
      const xText = side === 'left' ? 12 : width - 12;
      const xElbow = side === 'left' ? 76 : width - 76;
      const anchor = side === 'left' ? 'start' : 'end';
      return entries.map(e => {
        const yClamped = Math.max(minY, Math.min(maxY, e.y));
        const labelText = truncateLabel(e.item.f.name, 12);
        return (
          `<polyline class="map-leader" fill="none" points="${e.ax.toFixed(1)},${e.ay.toFixed(1)} ${e.bx.toFixed(1)},${yClamped.toFixed(1)} ${xElbow},${yClamped.toFixed(1)}"/>` +
          `<text class="map-feat-label ${e.item.i === activeFeature ? 'is-active' : ''}" x="${xText}" y="${(yClamped + 3.5).toFixed(1)}" text-anchor="${anchor}" data-feature="${e.item.i}">${escHtml(labelText)}</text>`
        );
      }).join('');
    }

    // Coordinate jump/search highlight arc
    let highlightMarkup = '';
    if (highlightRange && highlightRange.start >= 1 && highlightRange.end >= 1) {
      const d = arcPathCircular(cx, cy, 144, highlightRange.start, highlightRange.end, len);
      const hLabel = highlightRange.label || `${highlightRange.start.toLocaleString()}–${highlightRange.end.toLocaleString()} bp`;
      highlightMarkup =
        `<path class="map-highlight-arc" d="${d}"/>` +
        `<text class="map-highlight-label" x="${cx}" y="${height - 6}">${escHtml(hLabel)}</text>`;
    }

    const emptyNotice = sel.total === 0
      ? `<text class="map-empty-note" x="${cx}" y="${cy + 34}">无 Feature 注释</text>`
      : '';

    const svg =
      `<svg class="map-svg map-svg-circular" viewBox="0 0 ${width} ${height}" role="img" aria-label="环状 DNA 质粒 feature 图谱">` +
      `<circle class="map-ring" cx="${cx}" cy="${cy}" r="${ringR}"/>` +
      `<circle class="map-inner" cx="${cx}" cy="${cy}" r="50"/>` +
      tickSvg +
      paths +
      highlightMarkup +
      layoutSide(leftLabels, 'left') +
      layoutSide(rightLabels, 'right') +
      `<text class="map-center-title" x="${cx}" y="${cy - 4}">${len.toLocaleString()} bp</text>` +
      `<text class="map-center-sub" x="${cx}" y="${cy + 14}">CIRCULAR</text>` +
      emptyNotice +
      `</svg>`;

    return wrapMapMarkup(svg, plasmid, sel, options);
  }

  function wrapMapMarkup(svg, plasmid, sel, options) {
    let captionText;
    let toggleBtn = '';
    if (sel.total === 0) {
      captionText = `0 个注释区段 · ${Number(plasmid.length || 0).toLocaleString()} bp · ${plasmid.circular ? '环状序列' : '线性序列'}`;
    } else if (sel.isLimited) {
      captionText = `已显示 ${sel.drawn.length} / 共 ${sel.total} 个注释区段${sel.extraCount ? `（含 ${sel.extraCount} 个搜索/选中高亮段）` : ''}`;
      toggleBtn = ` <button type="button" class="map-toggle-all" data-map-toggle-all="true">查看全部 (${sel.total})</button>`;
    } else if (options.showAll && sel.total > (options.maxSegments ?? DEFAULT_SEGMENT_LIMIT)) {
      captionText = `已显示全部 ${sel.total} 个注释区段 · 悬停查看名称，点击查看注释`;
      toggleBtn = ` <button type="button" class="map-toggle-all" data-map-toggle-all="false">收起至前 ${options.maxSegments ?? DEFAULT_SEGMENT_LIMIT} 段</button>`;
    } else {
      captionText = `${sel.total} 个注释区段 · 悬停查看名称，点击查看注释`;
    }
    return (
      `<div class="map-wrap" data-topology="${plasmid.circular ? 'circular' : 'linear'}" data-drawn-segments="${sel.drawn.length}" data-total-segments="${sel.total}">` +
      svg +
      `<div class="map-tooltip" id="map-tooltip" role="tooltip"></div>` +
      `<div class="map-caption"><span>${captionText}</span>${toggleBtn}</div>` +
      `</div>`
    );
  }

  function renderEnhancedMap(plasmid, options = {}) {
    const allSegments = collectDrawableSegments(plasmid);
    const sel = selectSegments(allSegments, options);
    if (plasmid && plasmid.circular) {
      return renderCircularMap(plasmid, sel, options);
    }
    return renderLinearMap(plasmid || { length: 0, circular: false, features: [] }, sel, options);
  }

  const api = {
    MAP_TYPE_COLORS,
    DEFAULT_SEGMENT_LIMIT,
    collectDrawableSegments,
    selectSegments,
    renderEnhancedMap,
    renderLinearMap,
    renderCircularMap,
  };

  root.PlasmoraMap = api;
  root.renderEnhancedMap = renderEnhancedMap;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
