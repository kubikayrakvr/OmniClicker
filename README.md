# OmniClicker

An auto clicker, keyboard presser and macro tool for Windows.

**Download:** get the latest `OmniClicker.zip` from the [Releases](../../releases) page, unzip it, and run `OmniClicker.exe`. Nothing needs to be installed.
Keep the folder together, because the exe needs its `_internal` folder. Your settings, macros, images and profiles are saved inside that folder.

Built with Python, Tkinter, pynput and OpenCV.

## Default hotkeys (they work while you're in other apps)
| Key | Action |
|-----|--------|
| F6  | Mouse clicker on/off |
| F7  | Keyboard presser on/off |
| **F8** | **Stop everything** |
| F9  | Record a macro / stop recording |
| F10 | Play / stop the current macro |
| F11 | Trigger on/off |

You can change every hotkey on the *Hotkeys & Settings* tab. There's also a hold-to-run option, where a hotkey only runs while you hold it down.

There are two emergency stops: move the mouse hard into the top-left corner of the screen, or (if you turn it on in Tools) just move the mouse or type yourself.

## Tabs
- **Mouse:** clicks on a timer, with optional random timing.
  - Left, right or middle button; single, double, triple or hold clicks.
  - Where it clicks: the cursor, a fixed point, a random spot in an area, or a list of points it cycles through.
  - Runs until stopped, for N clicks, or for a set time.
- **Keyboard:** presses a key or a sequence like `1, 2, ctrl+c`, holds a key down, or types text repeatedly.
- **Macros:** record or build step lists, then save them as `.json` files. Undo/redo with Ctrl+Z / Ctrl+Y.
  - **Mouse / keyboard steps:** click, move, scroll, key presses, typing text.
  - **Timing:** wait, random wait, *wait until a pixel color / an image appears* (with an optional time limit).
  - **Logic:** *Label* plus *Go to label* for loops (forever, or N times), *If pixel color* and *If image on screen* to branch, and *Stop*.
  - **Data:** *Read next line from file* walks through a CSV/TXT file one row per loop. Type `{col1}`, `{col2}` or `{line}` to fill forms with it.
  - **Other:** run another macro file, or open a program, file or URL.
  - In typed text: `{enter}` `{tab}` `{ctrl+a}` `{wait:500}` `{loop}` `{date}` `{time}` `{rand:1:100}`.
- **Triggers:** watch a pixel's color or a captured image. When it appears (or disappears), the app clicks it, presses keys or plays a macro.
- **Scheduler:** start any task every day at a set time, once, or every N minutes. You can also make it stop after X minutes.
- **Text Expander:** type an abbreviation like `;sig` anywhere and it turns into the full text.
- **Tools:**
  - **Window targeting:** it pauses whenever a different window is in front.
  - **Smooth mouse movement:** the cursor travels to targets like a real hand instead of jumping.
  - **Safety stops** (corner / take over).
  - **When a run finishes:** play a sound, show a notification, lock, sleep or shut down. Sleep and shutdown give you 30 seconds to cancel.
  - **Anti-idle:** keeps you "online" and stops the screen from locking.
- **Hotkeys & Settings:** hotkeys, hotkey-bound macro files, start delay, tray icon, mini status window, red rings where clicks happen, and import/export of profiles. Quick profile switching is at the top of the window.

## Notes
- **Image search** works best when you capture a small, distinctive piece of the screen. Use the *Test* button to check it. It looks for the exact pixels, so it won't find the image if the display scaling or zoom changes.
- **SmartScreen or Defender may warn about the app.** Unsigned apps that read keyboard input often trigger this. It's a false positive.
- **Games:** some games with anti-cheat block simulated input. Using macros in online games can break their rules and get your account banned.
- **If something isn't working:** run `OmniClicker.exe --selftest`. It writes `omniclicker_selftest.txt` next to the exe.

## Building from source
Requires Python 3.8+ on Windows. Clone the repo, then:
- `build_exe.bat` rebuilds the app into `OmniClicker\`. Your saved files there are kept.
- `build_exe.bat portable` makes a single `OmniClicker-portable.exe`. It's easier to share but takes about 10 seconds to start.
- To run from source: `pip install pynput pillow pystray numpy opencv-python-headless`, then `python omniclicker.py`.

Source files:
| File | What it holds |
|------|---------------|
| `omniclicker.py` | The window and all the tabs |
| `oc_engine.py` | Clicking, typing, the macro runner, the recorder, hotkeys |
| `oc_widgets.py` | Pop-up windows and overlays |
| `oc_vision.py` | Image search |
| `oc_util.py` | Shared helpers |
