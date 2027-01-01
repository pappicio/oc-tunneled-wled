# OC Tunneled WLED

[OpenCreator WLED](https://github.com/pappicio/oc-wled) for the **SBC** (Raspberry, Radxa, Orange Pi...) of a Creator 5 with
OpenCreator: a WLED strip that shows what the printer is doing. In Python, standard library only: **nothing is compiled and
no service runs on the printer**.

<img src="docs/web-page.png" alt="Settings page with the live preview of the strip" width="700">

> **Disclaimer**
>
> This plugin is provided "as is", without warranty of any kind, express or implied. Whoever installs or uses it does so entirely at
> their own risk and under their own full responsibility. To the maximum extent permitted by law, the author accepts no
> liability of any kind for any damage, loss or injury, direct or indirect, to the printer, to prints, to property, to data or
> to people, arising from installing it, using it or not being able to use it. By installing it you accept these terms.

Same page, same settings, same effects and same light as the version for the printer.

## Printer or SBC?

| Where | Plugin |
|---|---|
| **SBC** (this one, in Python) | `oc-plugin install https://github.com/pappicio/oc-tunneled-wled` |
| **Printer** (native C) | `oc-plugin install https://github.com/pappicio/oc-wled` |

**Only one of the two is installed.** If the printer already has its own, this installer says so and stops. To move here: run it
once (it **copies the settings** of the one on the printer), remove that one on the printer, run it again.

It works in **tunneled and in SoC mode**, as long as the SBC is on: it asks the Mode Monitor of the SBC which mode is in use, and
reads the Moonraker of the machine that is printing.

## Install

On the SBC, as your normal user (for example `pi`), with Python 3.9 or newer:

    oc-plugin install https://github.com/pappicio/oc-tunneled-wled

Then open `http://<SBC IP>:8790/` (also in the Mainsail menu, "OC WLED"), tab **WLED**, and press **Search**. In WLED
enable **Config > Sync Interfaces > Receive UDP realtime**. Update: `oc-plugin update oc-tunneled-wled`. Remove:
`oc-plugin remove oc-tunneled-wled`; the settings stay in `~/printer_data/oc_wled_data`.

## The strip

You need an ESP32 with [WLED](https://install.wled.me) 0.14 or newer, on the same network, and an addressable strip with its own
power supply. Which strip, how many amperes, wiring and mounting are in the
[README of oc-wled](https://github.com/pappicio/oc-wled#requirements): nothing changes here.

> **230 V can kill.** Unplug everything before touching the wires.

![Wiring of power supply, ESP32 and LED strip](docs/wiring.svg)

## What it does

- **Heating** gradient, **ready**, **printing** with a glow that follows the carriage, **paused**, **complete**, **cancelled**,
  **cooldown**, **error**, **idle**, waiting for Klipper. Each one can be changed, tested or switched off.
- Three virtual segments (X1, Y, X2) on one strip, with calibration and tests.
- **Layer effects**: 56 ready-made, and an editor to make, export and import others. The files are the same as oc-wled's.
- **WLED tab**: search, network, name, number of LEDs, data pin and light at power-on.
- Macros `WLED_ON`, `WLED_OFF`, `WLED_TOGGLE`, `WLED_BRIGHTNESS BRIGHTNESS=1..100`, here and on the printer.
- With a strip the printer's own light is not needed: `[led chamber_led]` is written in our own file (`oc-tunneled-wled.cfg`) with
  `initial_WHITE: 0.0`. If you change the value it is kept; if the section is already yours it is not touched.

- **A page on the touchscreen** of the printer, with [HappyScreen](https://opencreatorcfw.github.io/happyscreen/) 0.8.0 or newer:
  strip on and off, brightness, what it is showing, and a button for each action and effect that you tick with **HappyScreen**
  in the settings page (up to 40). A tap plays it for 10 seconds, or until a print starts with **Keep it on**. It is in **Settings**, **HappyPlugins**; for a tile on
  the home screen hold a widget there and add **WLED**. Without HappyScreen nothing is installed on the printer.

**Add to HappyScreen**, under the tabs of the settings page, puts the page on the touchscreen or takes it away; the ticks stay.
The switch and the ticks are kept on the printer, in its API Server, so they are the same for this plugin and for oc-wled: they are read when
the plugin starts, when its web page or the one on the touchscreen opens and when the mode changes, and written only when one changes. The page talks with this plugin through Moonraker, never through Klipper: it can be used during a print. The API Server of the
printer (1.24.10 or newer) puts it there. The macros of the printer are written through its Moonraker in SoC mode, and through its
[API Server](https://github.com/pappicio/api-server) (1.24.6 or newer) in tunneled mode, when that Moonraker is off.

## Files

| | |
|---|---|
| `app/oc_wled.py` | the service: page, API, loops |
| `app/engine.py` | from the state of the printer to the frame |
| `app/layers.py`, `app/wledfx.py` | layer effects, and those in the style of WLED |
| `app/agent.py` | the answers for the page on the touchscreen, through Moonraker |
| `app/screen.py` | the ticks for the touchscreen, shared with the printer |
| `app/wled.py` | frames over UDP and the JSON API of WLED, always by IP |
| `tests/run.py` | the whole service against a fake strip and printer (`sudo python3 tests/run.py`) |

## What it installs or checks

The OpenCreator plugins work together, so installing or updating any of them checks that these are present on both
machines, and installs the missing ones:

| Machine | Plugin | What it is for |
|---|---|---|
| Creator 5 | [api-server](https://github.com/pappicio/api-server) | dashboard of the Creator, SoC / tunneled switch, sync with the SBC |
| SBC | [oc-tunneled-mode-monitor](https://github.com/pappicio/oc-tunneled-mode-monitor) | dashboard of the SBC, SoC / tunneled switch, sync with the Creator |

The two machines find each other with OpenCreator's own link ([oc-plugin link](https://opencreatorcfw.github.io/cfw/rpi-klipper/link/)): mDNS is not needed any more. The plugins opencreator-mdns and oc-tunneled-mdns are removed when all the plugins on both machines are up to date.

For itself, this plugin also installs or checks:

- the WLED macros and the light of the printer in `oc-tunneled-wled.cfg`, on the SBC and on the printer (a copy
  `.bak.oc-wled-<date>` is made first; Klipper is restarted only if something changed and nothing is printing)
- the Mainsail menu entry of the SBC
- the WLED page of HappyScreen, on the printer

- After `oc-plugin link` nothing asks for a password. Without the link the installer asks user, SSH port and password of the
  other machine; the password goes to `ssh` only and is not stored.
- **An update asks nothing** when everything is there. During a print nothing is installed on the other machine.
- **Uninstalling** removes only this plugin, never the ones in the table.

## Credits

The effects of the **WLED** list are inspired by those of [WLED](https://github.com/wled/WLED) by Christian Schwinne and the WLED
contributors, and were written from scratch: they contain no WLED code. This project is not affiliated with or endorsed by WLED.
