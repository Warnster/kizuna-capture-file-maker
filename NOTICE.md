# Licences

Kizuna capture file maker. Copyright 2026 Kizuna.

This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as
published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. It comes
with no warranty of any kind. The full text is in [LICENSE](LICENSE).

**A capture file is a program too.** It holds the sender (`maker/kzr.c`, `kzsnd.c`, `start.S`, `overlay.S`), built for one
game, so it is under the same licence. If you give a capture file to someone, also tell them where its source is: a link to
this repository, and to your changes if you made any.

## Work by others

`setup.sh` fetches these from their own homes. This repository holds only our changes to them.

| Project | What it does here | Licence |
|---|---|---|
| [melonDS](https://github.com/melonDS-emu/melonDS), copyright the melonDS team | The DS and DSi emulator. `emulator/melonds.patch` changes it, and our programs in `emulator/` are linked with it | GPL-3.0-or-later |
| [DraStic BIOS](https://github.com/melonDS-emu/melonDS/tree/master/freebios), copyright 2013 Gilead Kutnick, and melonDS's own additions | Free start-up code, part of melonDS. It takes the place of a console's own | BSD 2-clause, see its folder in melonDS |
| [Pico Loader](https://github.com/LNH-team/pico-loader), copyright 2025 the LNH team | Starts the game from the card. `loader/loader.patch` makes it install the sender | zlib, below |
| [FatFs](http://elm-chan.org/fsw/ff/), copyright ChaN | Reads the SD card in Pico Loader. `loader/loader.patch` changes its settings and disk files | FatFs licence, below |
| [libtwl](https://github.com/Gericom/libtwl), copyright 2024 Gericom | Used by Pico Loader | zlib |

Pico Loader contains more work by others; the licences are in its `licenses` folder. `setup.sh` keeps them in
`third_party/pico-loader/licenses`. If you give away the built loader, give those licences with it.

Pico Loader's licence, which covers the parts of its code in `loader/loader.patch` and the short `HELPER` sequence in
`maker/pack.py`. Files changed by Kizuna are marked by the patch itself:

> Copyright (c) 2025 LNH team
> 
> This software is provided 'as-is', without any express or implied
> warranty. In no event will the authors be held liable for any damages
> arising from the use of this software.
> 
> Permission is granted to anyone to use this software for any purpose,
> including commercial applications, and to alter it and redistribute it
> freely, subject to the following restrictions:
> 
> 1. The origin of this software must not be misrepresented; you must not
>    claim that you wrote the original software. If you use this software
>    in a product, an acknowledgment in the product documentation would be
>    appreciated but is not required.
> 2. Altered source versions must be plainly marked as such, and must not be
>    misrepresented as being the original software.
> 3. This notice may not be removed or altered from any source distribution.

FatFs's licence, which covers the parts of its files in `loader/loader.patch`:

> Copyright (C) 2018, ChaN, all right reserved.
>
> FatFs module is an open source software. Redistribution and use of FatFs in
> source and binary forms, with or without modification, are permitted provided
> that the following condition is met:
>
> 1. Redistributions of source code must retain the above copyright notice,
> this condition and the following disclaimer.
>
> This software is provided by the copyright holder and contributors "AS IS"
> and any warranties related to this software are DISCLAIMED.
> The copyright owner or contributors be NOT LIABLE for any damages caused
> by use of this software.
