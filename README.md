<div align="center">

<img src="io.github.voidrlm.Home.svg" width="112" alt="Home icon">

# Home

**Turn your smart plugs, lights and switches on and off from GNOME.**

Works with **23 brands and platforms**, side by side in one window, grouped by room: Tuya /
Smart Life (thousands of brands sold under their own names), TP-Link Kasa and Tapo, Philips Hue,
Home Assistant, IKEA, Shelly, LIFX, Govee and more. See the [full list](#supported-brands).

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![GTK 4 + libadwaita](https://img.shields.io/badge/GTK%204-libadwaita-4a86cf)
![Linux](https://img.shields.io/badge/platform-Linux-informational)
[![Latest release](https://img.shields.io/github/v/release/voidrlm/home)](https://github.com/voidrlm/home/releases)

[Install](#install) · [Link your accounts](#link-your-accounts) · [Supported brands](#supported-brands) · [Features](#features) · [Privacy](#privacy) · [FAQ](#faq)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="screenshots/devices.png">
  <img src="screenshots/devices-light.png" alt="Home showing scenes and device tiles grouped into Living Room, Bedroom and Kitchen, with lights that are on glowing yellow" width="860">
</picture>

</div>

## Install

Paste this into a terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/voidrlm/home/main/install.sh | bash
```

Home appears in your app grid. The installer:

- installs the few system packages it needs (it asks for your password once),
- puts the app in `~/.local/opt/home`, adds a launcher, and sets up the Tuya and Kasa
  libraries in a private folder. Nothing is installed system-wide,
- can be run again at any time to update to the latest release.

**Runs on:** Fedora 41+, Ubuntu 24.10+, Arch Linux and other distributions with libadwaita 1.6 or newer.

To remove it: `curl -fsSL https://raw.githubusercontent.com/voidrlm/home/main/install.sh | bash -s -- --uninstall`

## Link your accounts

Open the menu → **Settings** (<kbd>Ctrl</kbd>+<kbd>,</kbd>), find your brand (there's a search
button at the top) and press **Link**. Each brand's page says exactly what to enter.

<img src="screenshots/settings.png" alt="Settings listing Philips Hue, Home Assistant, IKEA DIRIGERA and other brands, each with a Link button" width="640">

**Tuya / Smart Life:** no developer account needed.

1. In the Smart Life (or Tuya Smart) app, go to **Me → Settings → Account and Security → User Code**.
2. Type that code into Home and press **Continue**.
3. Scan the QR code Home shows with the scan icon at the top right of the app's Home tab, and confirm.

Your rooms and Tap-to-Run scenes come along automatically. The confirmation screen on your phone
may say *Home Assistant*: Home uses the same official Tuya sign-in that Home Assistant does.

**Kasa:** enter the email and password of your TP-Link Kasa account. Newer Kasa firmware only
accepts commands after this; older devices work without it. Home finds Kasa devices on your
network by itself and shows a banner when one needs the login.

## Supported brands

| | Brand | How it connects | What you need |
|---|---|---|---|
| **Hubs** | Philips Hue | Hue Bridge, your network | Press the bridge button |
| | Home Assistant | Your Home Assistant | Address + long-lived access token |
| | IKEA DIRIGERA | DIRIGERA hub, your network | Press the hub's action button |
| | Zigbee2MQTT | Your MQTT broker | Broker address (+ login) |
| | deCONZ / Phoscon | ConBee / RaspBee gateway | Gateway address + "Authenticate app" |
| | Hubitat | Maker API, your network | The Maker API "Get All Devices" link |
| | openHAB | Your openHAB | Address + API token |
| | Domoticz | Your Domoticz | Address (+ login) |
| **Lights** | LIFX | LIFX cloud | Personal access token |
| | Govee | Govee cloud | API key from the Govee Home app |
| | WiZ (Philips Wi-Fi) | Your network | Nothing — found automatically |
| | Yeelight | Your network | Turn on LAN Control in the Yeelight app |
| | Nanoleaf | Your network | Hold the controller's power button |
| | Elgato Key Light | Your network | Nothing — found automatically |
| **Plugs and more** | Tuya / Smart Life | Tuya cloud | Scan a QR code with the Smart Life app |
| | TP-Link Kasa and Tapo | Your network | Your TP-Link account (newer firmware only) |
| | Shelly | Your network | Nothing (device password if you set one) |
| | Meross | Meross cloud | Meross account |
| | SwitchBot | SwitchBot cloud | Token + secret from the SwitchBot app |
| | VeSync (Etekcity, Levoit) | VeSync cloud | VeSync account |
| | Belkin Wemo | Your network | Nothing — found automatically |
| | Tasmota | Your network | Device addresses |
| | ESPHome | Your network | API encryption key |

Through Home Assistant, Hubitat, openHAB, Domoticz or Zigbee2MQTT you can reach almost anything
else, including Google, Alexa, SmartThings, Z-Wave and Matter devices.

Home has been tested against each brand's published API, but not every brand with real
hardware. If something doesn't work with yours, please
[open an issue](https://github.com/voidrlm/home/issues).

## Features

- **Tap a tile, or its power button, to switch it.** Lights that are on glow yellow, everything
  else turns blue. The title shows how many things are on.
- **IR remotes get a power button too:** it sends Power, or alternates On and Off for remotes that
  have separate keys.
- **Rooms** from Smart Life, Hue, Home Assistant, IKEA, Hubitat, LIFX and ESPHome; **scenes**
  from the Smart Life app. Scenes are one-tap buttons.
- **A shelf of rooms** stands beside the page once you have more than one room: a line for everything
  and one for each group and room, lit while something there is on, with the scenes under them. Pick
  a line to see that room alone. In a narrow window the shelf steps aside and the page shows every
  room.
- **Drag cards to arrange them.** Drop a card on another to take its place, or on a room's name to
  move it there. Your order is kept in `~/.config/home/layout.json`; **Reset Card Order** in the
  menu puts everything back.
- **Groups:** make your own with **New Group…** in the menu (<kbd>Ctrl</kbd>+<kbd>N</kbd>), such as
  "Desk" or "Movie Night", and drag cards into it from any room. A group has one **Turn On / Turn
  Off** button for everything in it; with the group open, the menu renames or deletes it. Deleting a
  group sends its cards back to their rooms.
- **Each room** shows how many things are on, with a **Turn Off** button for the whole room.
- **Multi-gang switches and power strips** get one tile per button or outlet.
- **Right-click (or long-press) a light** for a brightness slider. **Curtains** get open / stop / close.
- **IR remotes** from a Tuya IR blaster open a button pad (power, volume, channels, …).
  SwitchBot Hub remotes get on/off.
- **Robot vacuums:** tap to clean, right-click to send it back to the dock.
- **Sensors** show their reading, such as temperature, humidity, door open/closed, or low battery.
- **Live:** changes made from a wall switch or your phone show up right away.
- **Search** (<kbd>Ctrl</kbd>+<kbd>F</kbd>, or just start typing) filters by device, room or type.

<img src="screenshots/search.png" alt="Searching for 'lamp' shows only the Floor Lamp and Bedside Lamp tiles" width="640">

| Shortcut | Action |
|---|---|
| <kbd>Ctrl</kbd>+<kbd>F</kbd> | Search |
| <kbd>Ctrl</kbd>+<kbd>R</kbd> / <kbd>F5</kbd> | Refresh |
| <kbd>Ctrl</kbd>+<kbd>N</kbd> | New group |
| <kbd>Ctrl</kbd>+<kbd>,</kbd> | Settings |
| <kbd>Ctrl</kbd>+<kbd>W</kbd> | Close |

## Privacy

- **Logins, tokens and keys** for every brand except Tuya are kept in the GNOME keyring, never in
  a plain file.
- **Local brands** (Hue, IKEA, Shelly, WiZ, Yeelight, Nanoleaf, Elgato, Wemo, Tasmota, ESPHome,
  Kasa) are controlled directly on your network and never leave it.
- **Tuya:** Home talks to Tuya's cloud with Tuya's official
  [device-sharing SDK](https://github.com/tuya/tuya-device-sharing-sdk). The sign-in token is kept in
  `~/.config/home/auth.json`, readable only by you. **Unlink** in Settings revokes it.
- **Kasa:** everything stays on your local network through
  [python-kasa](https://github.com/python-kasa/python-kasa). Your Kasa login is stored in the GNOME
  keyring, never in a plain file.
- No analytics, no accounts of its own, no servers of its own.

## FAQ

**A device says Offline.** That comes from Tuya itself. Check that the device has power and Wi-Fi,
and that it shows online in the Smart Life app. Devices behind an offline hub (for example IR
remotes behind an IR blaster) go offline with the hub. Bluetooth-only devices are always offline here.

**A card says "Blocked by VPN".** Your VPN claims the same address range as your home network,
so traffic for the device goes into the VPN instead of to the device. Add a route for just that
device to your home Wi-Fi connection (replace the connection name and address with yours; `nmcli
con show --active` lists the names):

```sh
nmcli con modify "My Wi-Fi" +ipv4.routes "10.0.0.240/32" && nmcli device reapply wlan0
```

The route only applies on that Wi-Fi network. Reserving the device's address in your router keeps
it from changing. To undo it, run the same command with `-ipv4.routes`.

**My Kasa device doesn't appear.** It has to be on the same network as your computer. Press
refresh. If a banner asks for your Kasa account, link it in Settings.

**My device has more controls than on/off.** Home is deliberately simple: on/off, brightness,
curtains, IR buttons and scenes. Use a scene from the Smart Life app for anything fancier, and it
shows up in Home as a button.

**A brand found nothing.** Brands that find devices by themselves need your computer and the
devices on the same network, and some routers block discovery between Wi-Fi and wired. Enter the
address by hand where the link page offers it.

**Where are things stored?** Logins in the keyring (the Tuya token in `~/.config/home/auth.json`), the list of linked brands and a device cache in
`~/.config/home`, the device libraries in `~/.local/share/home/runtime`.

## License

[MIT](LICENSE)
