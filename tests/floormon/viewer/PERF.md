# Viewer 2D SVG — Performance Record

## Measurement status: unmeasured

Render time for the 2D SVG floor plan has not yet been measured in a live browser.

The 3D raycaster (DDA) was removed by user decision 2026-11-27 and replaced with
a 2D SVG navy-map style viewer (`floormon/viewer/viewer.js`). There is no longer
a per-frame render loop — the SVG is redrawn only on `setStatuses()` / `setDeviceTypes()`
calls or on user interaction (alert row click, theme toggle).

## How to measure

1. Serve `floormon/` with any static file server, e.g.:
   ```
   python -m http.server 8080 --directory floormon --bind 127.0.0.1
   ```
2. Open `http://127.0.0.1:8080/viewer/?floor=office1` in Chrome.
3. Open DevTools → Performance tab, record 5 seconds while calling
   `setStatuses({...})` from the console repeatedly.
4. Read the scripting time per call from the flame chart.

Alternatively, instrument `_render()` in viewer.js temporarily:
```js
// At start of _render():
const t0 = performance.now();
// At end:
console.log("render ms:", (performance.now() - t0).toFixed(2));
```

## Expected characteristics

- 2D SVG redraw on status change: not yet benchmarked — record results in the table below.
- If render time is consistently > 16 ms, consider incremental attribute updates
  (update fill/class only) instead of full SVG rebuild.

## Record results here

| Date | Chrome version | Rooms | Devices | Render ms (avg) | Notes |
|------|----------------|-------|---------|-----------------|-------|
| (not measured) | | | | | |
