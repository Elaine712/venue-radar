# 3D Perception & Multi-Modal Venue Radar

24/7 automated journal & conference submission monitor powered by **GitHub Pages** + **GitHub Actions** (auto-probing every 6 hours) + **Tabler UI**.

## Features
- **Zero-server 24/7 hosting** on GitHub Pages (`index.html` + `venues_data.json` + `live_cache.json`)
- **Automated 6-hour live probes** via GitHub Actions:
  - Official publisher / CFP homepage reachability, latency & CFP keyword signals
  - Live **OpenAlex** journal metrics (`2yr_mean_citedness`, `h-index`)
  - Live **ccfddl** conference deadlines
- **Direct in-browser refresh** (CORS-enabled OpenAlex + jsDelivr `ccfddl` live fetch)
- **Personal submission tracker** saved in browser `localStorage` (with JSON export/import backup) and 1-click UTF-8-BOM Excel CSV export
- **Dual-mode support**: works seamlessly both on GitHub Pages and locally via `启动投稿监控器.bat` (`http://127.0.0.1:8765`)
