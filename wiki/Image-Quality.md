# Image quality

The launch camera runs at high gain for its 500 fps, so its frames are grainy.
Turn on **denoise** (on the settings page, or `--denoise`) and the overlay and
viewers **average each pixel with the same pixel in the frames around it, where
it isn't changing**: the still floor gets smoothed (noise drops from ~5.8 to
~2.6 grey levels) while the moving club and ball stay sharp. It's off by default. The spin camera's
strobe-lit frames are clean already.

## Shadows and edges

The launch camera's scene is also **very dark**: half the pixels sit at 14/255
or below, and only the ball and the club's edges are bright, so the shaft, the
club and the room barely show. After denoising, the overlay and viewers
**lift the shadows**: a tone curve sets the clip's black point and eases into
the highlights, so the ball keeps its shading instead of clipping. The lift is
**motion-aware**. The club only shows as its bright edges (its dark body is as
dark as the turf), so lifting everything alike would bring the turf up to the
club. So whatever moves and is brighter than the clip's still background gets the
full lift (the clip's median brightness at 50/255), while the still turf and room
get a gentler one (28/255): visible, but well below the club. A clip that's
bright already isn't darkened.

They also **sharpen edges**: each pixel is pushed away from its neighbours'
average, but only where it differs from them by more than 3 grey levels, so the
club, shaft and ball get crisper while the floor's grain is left alone. 
`--no-enhance` turns it off. `impact.png` gets the same
treatment. The spin camera is left as captured.

## Ball crop

The **ball crop** finds the ball (a bright, roughly round blob, so club shafts,
the club's marker and floor reflections are ignored) and centres a 640×192
window on where it is at the start of the clip. The window then stays put, so
you see the club come in and the ball leave. Near the edge of a camera's view
the window extends into black so the ball still starts in the middle.
`--crop follow` instead re-centres the window on the ball in every frame; once
the ball has left the view, it stays where the ball was last seen.

## Speed

With numpy (built into the executables; `pip install numpy` from source) a new shot takes
about 0.2 s to render, or 0.3 s with denoise. Without it the pictures are identical, but
rendering takes several times as long. `square_impact version` shows which is in use.
