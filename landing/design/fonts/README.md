# Web fonts

The landing site serves its own fonts. No page loads a font from a third party.

| File | Font | Source | License |
|---|---|---|---|
| `Inter-latin.woff2` | Inter 4.1 | `web/InterVariable.woff2` in `Inter-4.1.zip`, https://github.com/rsms/inter/releases/tag/v4.1 | SIL OFL 1.1, `Inter-LICENSE.txt` |
| `SpaceGrotesk-latin.woff2` | Space Grotesk 2.0.0 | `woff2/SpaceGrotesk[wght].woff2` in `SpaceGrotesk-2.0.0.zip`, https://github.com/floriankarsten/space-grotesk/releases/tag/2.0.0 | SIL OFL 1.1, `SpaceGrotesk-OFL.txt` |
| `NotoSansHebrew-hebrew.woff2` | Noto Sans Hebrew 3.001 | `NotoSansHebrew/unhinted/slim-variable-ttf/NotoSansHebrew[wght].ttf` in `NotoSansHebrew-v3.001.zip`, https://github.com/notofonts/hebrew/releases/tag/NotoSansHebrew-v3.001 | SIL OFL 1.1, `NotoSansHebrew-OFL.txt` |

The full files are large: 352 KB for Inter. A browser downloads the whole file, so we make them smaller:

- Keep only Latin and Latin Extended characters. The `unicode-range` in `style.css` lists the same ranges.
- Inter: fix the optical size axis at its default (14) and keep weights 400 to 700.
- Space Grotesk: keep weights 500 to 700.
- Noto Sans Hebrew: keep only Hebrew characters and weights 400 to 700. Inter and Space Grotesk have no Hebrew letters, so `style.css` uses this file under both family names, for Hebrew characters only.

The result is 77 KB for Inter, 30 KB for Space Grotesk and 11 KB for Noto Sans Hebrew. The pages preload the two Latin files. The Hebrew file downloads only on a page that contains Hebrew.

## Rebuild the files

Do these steps if you need more characters or weights. The tools are in `landing/requirements.txt`.

1. Download and unzip the release zips from the table above.
2. In the repo root, activate the venv: `source .venv/bin/activate`. Install the tools: `pip install -r landing/requirements.txt`.
3. Set the character ranges:

   ```bash
   U="U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD,U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF"
   ```

4. Build the Inter file:

   ```bash
   fonttools varLib.instancer InterVariable.woff2 opsz=14 wght=400:700 -o Inter-inst.ttf
   pyftsubset Inter-inst.ttf --unicodes="$U" --flavor=woff2 --output-file=landing/design/fonts/Inter-latin.woff2
   ```

5. Build the Space Grotesk file:

   ```bash
   fonttools varLib.instancer "SpaceGrotesk[wght].woff2" wght=500:700 -o SG-inst.ttf
   pyftsubset SG-inst.ttf --unicodes="$U" --flavor=woff2 --output-file=landing/design/fonts/SpaceGrotesk-latin.woff2
   ```

6. Build the Hebrew file:

   ```bash
   fonttools varLib.instancer "NotoSansHebrew[wght].ttf" wght=400:700 -o Hebrew-inst.ttf
   pyftsubset Hebrew-inst.ttf --unicodes="U+0307-0308,U+0590-05FF,U+200C-2010,U+20AA,U+25CC,U+FB1D-FB4F" --flavor=woff2 --output-file=landing/design/fonts/NotoSansHebrew-hebrew.woff2
   ```

7. If you changed a weight range, change `font-weight` in the `@font-face` rule in `style.css` to match.
8. If you changed the character ranges, change `unicode-range` in `style.css` to match.
