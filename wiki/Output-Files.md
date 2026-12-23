# Output files

`square_impact version` shows where shots are saved. Each one gets a folder,
`shots/<date>_<time>_shot_<boards>/` (e.g. `…_shot_r1+r2`):

- `r1_cam0_<buffer>.pgm`: launch-camera frames (1280×192, 8-bit grayscale), contact ±30
- `r2_cam0_<buffer>.pgm`: spin-camera frames (1280×384), the strobe-lit burst ±2
- `meta.json`: one segment per board: frame order, contact / first lit frame,
  time offsets, the Omni's event frame
- `impact.png`: a still of the moment of impact at full resolution: the launch
  camera's contact frame above the spin camera's first strobe-lit frame
- `sheet_r1_cam0.png`, `sheet_r2_cam0.png`: contact sheets

Saved files are always the full, unprocessed frames; trimming, denoising and
cropping only happen when a shot is shown. `impact.png` follows your denoise and
enhance settings.

## How many are kept

Only the **5 newest** captures are kept; older ones are deleted after each new shot.
Change the number with `keep_captures` on the [settings page](Settings.md).

**To keep a shot for good, rename its folder** to anything that doesn't start with the
date and time (say `best-drive`), or move it out of `shots/`. `square_impact view DIR` still
opens it.
