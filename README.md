# Home

A simple GTK4 app to turn your Tuya / Smart Life devices on and off.

- Sign in by scanning a QR code with the Smart Life (or Tuya Smart) app. No Tuya developer account needed.
- Devices grouped by room; tap a tile to switch it. Multi-gang switches get one tile per gang.
- Right-click (or long-press) a light for brightness; curtains get open/stop/close.
- Tap-to-Run scenes appear as buttons at the top.
- Changes made elsewhere (wall switch, phone) show up live.

Runs `~/.local/bin/home`. On first start it sets up a small runtime with Tuya's official
`tuya-device-sharing-sdk` in `~/.local/share/home/runtime`. Your sign-in token is kept in
`~/.config/home/auth.json` (readable only by you).
