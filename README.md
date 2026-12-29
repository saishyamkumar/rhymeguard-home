# RhymeGuard Home — Nursery-Rhyme-Free YouTube for Your Home Network

**RhymeGuard Home** is a self-hosted, zero-dependency, mobile-first YouTube web app (PWA) and PIN-protected Parental Dashboard designed for phones and tablets on your home Wi-Fi.

All searches, home feeds, video playback checks, and "Up Next" recommendations run through your local server, automatically filtering out nursery rhyme channels (CoComelon, Pinkfong, Baby Shark, Super Simple Songs, Little Baby Bum, ChuChu TV, BabyBus, Bebefinn, LooLoo Kids, etc.), nursery rhyme titles/keywords, and toddler song patterns—**with no YouTube API key required**.

## Features

- **Zero External Dependencies & No API Key Needed**: Runs directly on Python 3.9+ using only the standard library and YouTube's public Innertube endpoints (with optional YouTube Data API v3 support in Settings).
- **Mobile & Tablet PWA**: Installs cleanly on iPhone, iPad, and Android via **Add to Home Screen** for a full-screen, app-like experience.
- **Multi-Layer Nursery Rhyme Filter**:
  - 55+ built-in blocked nursery rhyme channels (normalized matching catches spacing/punctuation variants and re-uploads).
  - 95+ built-in nursery rhyme keywords & phrases.
  - Smart heuristic detection (`Relaxed`, `Standard`, or `Strict`) for unlisted channels and compilations.
  - Filters **search queries**, **search results**, **direct video playback**, and **Up Next related videos**.
  - Parent allowlist overrides for specific channels or video IDs.
- **PIN-Protected Parent Dashboard** *(default PIN: `1234`)*:
  - Live filter tester (test any YouTube URL, title, or channel name).
  - Add/toggle/delete rules and restore presets anytime.
  - Activity log showing blocked searches, blocked videos, and watched videos with one-tap **Block Channel** / **Allow Video** actions.
  - Optional **Quiet Hours / Bedtime Pause** schedule.
  - Customizable safe home-screen topics.

## Quick Start (Mac, Linux, or Raspberry Pi)

```bash
python3 run.py
```

By default, RhymeGuard listens on `0.0.0.0:8080` and prints the exact home Wi-Fi URL (for example, `http://192.168.1.42:8080`).

Optional flags:

```bash
python3 run.py --port 8080 --host 0.0.0.0
```

## Quick Start (Docker)

```bash
docker compose up -d
```

## Setting Up Phones & Tablets on Your Home Wi-Fi

1. **Start RhymeGuard** on your Mac, home server, or Raspberry Pi.
2. **Open the printed LAN URL** (e.g. `http://192.168.1.42:8080`) on your child's phone or tablet connected to the same Wi-Fi.
3. **Install it as a Home Screen App**:
   - **iPhone / iPad (Safari)**: Tap **Share** → **Add to Home Screen**.
   - **Android (Chrome)**: Tap the menu (**⋮**) → **Add to Home screen / Install app**.
4. **Disable the Unfiltered YouTube App** so kids only watch through RhymeGuard:
   - **iPhone / iPad**: Go to **Settings → Screen Time → Content & Privacy Restrictions** → remove/restrict the YouTube app and limit `youtube.com` under Web Content.
   - **Android**: Use **Google Family Link** to block the YouTube app and restrict `youtube.com` in Chrome.
5. **Change the Default Parent PIN**: Tap the **Parents** lock icon in the top-right corner, enter `1234`, and update your PIN under **Settings**.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
