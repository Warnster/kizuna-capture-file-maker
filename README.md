# Kizuna capture file maker

Kizuna capture shows a DS game on your computer while you play it on a DSi with a DSpico flashcart. The DSi sends what the
game draws, and the computer draws it again. For this, each game needs a **capture file** (`CODE.kzr`) on the SD card.

Ready-made files for many Pokémon games are on the [setup page](https://capture.kizuna.trading). This tool makes a file from
**your own copy** of a game, on your own computer. You bring the game and a save. The tool plays the game in an emulator,
finds every place in the game that draws, and builds the file.

- The finished file holds none of the game's code or pictures. The tool checks this every time.
- Nothing is sent anywhere. `setup.sh` downloads source code; after that, everything runs on your computer.
- No files from a DS or DSi console are needed.

## What works

| Games | |
|---|---|
| Pokémon Diamond, Pearl, Platinum, HeartGold, SoulSilver, Black, White, Black 2, White 2 | English, Japanese and Korean versions |
| Other DS games | Experimental: you write the button presses yourself, and it may not work |

Not every version was tried with this tool. If yours does not work, that is useful to know: please open an issue.

A file fits exactly one version of a game. If the file and the game do not match, the game starts normally, without capture.

## What you need

A Mac or a Linux computer with about 3 GB of free space. On Windows, use WSL (Ubuntu) and follow the Linux steps; this is not
tested.

**Mac** (with [Homebrew](https://brew.sh)):

```bash
brew install cmake arm-none-eabi-gcc
```

**Ubuntu or Debian**:

```bash
sudo apt install git cmake g++ zlib1g-dev python3 gcc-arm-none-eabi
```

**The loader** also needs one of these two. For Diamond, Pearl and Platinum you can go without, if you also skip the check.

- [Docker](https://docs.docker.com/get-docker/), running while you do the setup, or
- [BlocksDS](https://blocksds.skylyrac.net/docs/setup/), installed on your computer.

Then build everything. The first time takes a few minutes:

```bash
./setup.sh
```

## Make a file

You need the game as a `.nds` file, made from your own cartridge, and a plain save (`.sav`, 512 KB) as a flashcart writes it.

**1. Stand in the right place and save.** The tool presses buttons that were written for one place in each game:

| Game | Stand here |
|---|---|
| Diamond, Pearl | Route 201, next to the tall grass near Twinleaf Town |
| Platinum | Lake Verity, just below the tall grass |
| HeartGold, SoulSilver | Route 29, at the edge of the tall grass |
| Black, White | Outside in Nuvema Town |
| Black 2, White 2 | In the Pokémon Center of Aspertia City |

A save from the start of the game is best: you have a first Pokémon and little else. Then the menus look the way the button
presses expect. The tool reads the save first and tells you if the player stands somewhere else. With `--move` it puts the
player in the right place for you. It only ever changes its own copy of the save.

**2. Run it:**

```bash
./make.py "My Game.nds" "My Game.sav" --check
```

**3. Look at the pictures** in `work/CODE/scenes`. Each one should show the screen it is named after: `party.png` the party,
`bag.png` the bag, `battle.png` a battle (not made for the Black and White games). If one shows something else, the file still works, but the page may show mistakes on
the screens the tool never reached.

**4. Copy `work/CODE/CODE.kzr` to the SD card**, into the folder `/_pico/redraw`. The card must be set up for Kizuna capture:
the [setup page](https://capture.kizuna.trading) does that.

### With or without the check

`--check` plays the game once more, now with your file, as a DSi would. It compares every redrawn picture with the game's own.
**We advise it.** Without it you can still use the file, but you find out on your DSi whether it works.

The check is an **emulator** test. It shows that the game starts, does not crash and is drawn correctly. It cannot show how a
real DSi behaves. Keep a backup of your save before you try a new file.

A few wrong frames are normal, mostly when the picture starts.

### More options

| Option | |
|---|---|
| `--move` | Put the player in the right place, in a copy of the save |
| `--rooms` | Also play in 20 to 30 other rooms. Finds a little more; about 15 minutes longer |
| `--jobs=N` | How many emulators run at the same time with `--rooms` (default 2) |
| `--out=FOLDER` | Where to work (default `work/CODE`) |

### Korean versions

An English or Japanese save does not load in a Korean game. Use a save made with the Korean game. If you have just started,
the menu may be in touch mode, and the usual button presses miss it. For HeartGold and SoulSilver, use the other list:

```bash
./make.py "My Game.nds" "My Game.sav" --play=maker/plays/hgss-newgame-scenes.txt --check
```

## Other games (experimental)

You write the button presses. The tool must see each kind of screen once: title, walking, menus, battles. Make a text file:

```
# scene title
run 600
press A
run 300
# scene overworld
hold LEFT 16
hold RIGHT 16
run 60
# scene menu
press START
run 90
```

- `# scene NAME` starts a new screen. One scene must be named `overworld`: a quiet moment in the middle of the game. Or name
  another one with `--pack=NAME`.
- `press A` presses a button. `hold LEFT 16` holds it for 16 frames. `run 60` waits 60 frames, about one second.
  `tap 128 96` touches the screen. `press A+B` presses two together. The full list is at the top of `emulator/main.cpp`.

```bash
./make.py "My Game.nds" "My Game.sav" --play=my-presses.txt --check
```

The game must be built with Nintendo's usual tools of its time, because the tool looks for known routines. If it stops with an
error, the game is most likely of a kind it does not know. Lists for other games are welcome.

## What you may share

- **The capture file**: yes. It is under the GPL, like this tool. Say where the source is: a link to this repository is enough.
- **Everything else in `work/`**: no. It holds the game's memory, its pictures and your save. The same goes for the game itself.

Please attach no games, saves or files from `work/` to an issue. The text the tool prints is what helps.

## Help

This tool is provided as is, without warranty. Issues are welcome on GitHub, but we can't promise when we reply. We can't help
with single games, and we don't host files made by others. Kizuna support helps only with the files on our setup page.

## How it works

1. `maker/coverage.py` plays the game in an emulator (a changed [melonDS](https://melonds.kuribo64.net)) and notes every
   instruction that writes to the graphics hardware.
2. `maker/scan.py` and `maker/romscan.py` search the rest of the game's code for more of them.
3. `maker/gen.py` builds the sender (`maker/kzr.c`) for this game, with a small detour for each of these places.
4. `maker/pack.py` writes the file. Where the sender needs a word of the game, the file has a hole. The loader on the card
   ([Pico Loader](https://github.com/LNH-team/pico-loader) with our changes) fills the holes from the game when it starts.
5. `maker/nogamewords.py` checks that no word of the game is in the file.
6. `maker/proof.py` is the check.

The tests need no game: `python3 -m unittest discover tests`

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE), and [NOTICE.md](NOTICE.md) for the work by others that this is built on.

This project is not connected to Nintendo, Creatures or Game Freak. Pokémon and Nintendo DS are their trademarks.
