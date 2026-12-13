# POTA Rove Video

Turn your [Parks on the Air](https://parksontheair.com) ADIF logs into a short animated map video. A little car drives between your parks on a local map while every contact arcs out across the continent, in the order it went into the log.

![Preview of the rove video](examples/preview.gif)

*W3DAX's four-park Chesapeake Bay rove, 12 Dec 2026: 49 contacts, 24 park-to-park. [Full video with sound](examples/w3dax_rove.mp4).*

## Quick start

```bash
pip install -r requirements.txt          # numpy + pycairo
python pota_rove_video.py park1.adi park2.adi park3.adi -o rove.mp4
```

You also need **ffmpeg** on your PATH. If you don't have it, `pip install imageio-ffmpeg` works too.

That's it. The first run downloads about 2 MB of map outlines and caches them in `~/.cache/pota_rove`. A typical rove renders in under 15 seconds.

## What it does with your logs

- **Works with most loggers.** Tested with POTACAT and World Radio League exports; anything that writes standard ADIF should work. One file per park or one file for the whole day, either way.
- **Groups contacts by park** using `MY_POTA_REF` (or `MY_SIG_INFO`), then plays the parks in time order.
- **Looks up park names and positions** from the POTA API.
- **Places each contact** by `LAT`/`LON`, then `GRIDSQUARE`, then the centre of its US state. Contacts with none of those are counted but not drawn.
- **Drops duplicates**, such as one contact logged as both POTA and WWFF.
- **Fits the maps automatically:** the big map to wherever your contacts are, the inset to your parks.
- **Finishes with a summary card:** contacts, park-to-park, states and countries, and your farthest contact.

## Options

| Option | What it does |
|---|---|
| `-o FILE` | Output file (default `rove.mp4`) |
| `--track drive.gpx` | Draw your real drive from a GPX or GeoJSON track |
| `--roads` | Get driving routes between parks from the public OSRM server |
| `--config FILE` | JSON file for titles and fine-tuning (see below) |
| `--km` | Distances in kilometres |
| `--no-sound` | Skip the ping per contact |
| `--stills 5 20 38` | Save PNG frames at those times instead of a video, handy for previewing |

Without `--track` or `--roads`, the drive is drawn as straight lines between parks.

## Fine-tuning with a config file

Every key is optional. [`examples/w3dax_config.json`](examples/w3dax_config.json) is the file that made the example video.

```json
{
  "title": "Four parks, one afternoon",
  "tagline": "A Chesapeake Bay POTA rove",
  "place": "Maryland",
  "units": "mi",
  "parks":    { "US-1595": { "name": "Sandy Point", "lat": 39.0209, "lon": -76.4071 } },
  "contacts": { "K5SNS": [34.83, -92.22] },
  "legs":     [ [[-76.4071, 39.0209], [-76.3534, 38.9563]] ],
  "inset_geojson": "path/or/url/to/shoreline.geojson",
  "inset_labels":  [ ["Chesapeake Bay", -76.372, 39.045] ]
}
```

- `parks` overrides the name or position of a park (useful offline or for a short display name).
- `contacts` pins a callsign to an exact spot when the log has no grid square.
- `legs` is a hand-drawn drive: one list of `[lon, lat]` points per leg between stops.
- `inset_geojson` gives the local map a detailed shoreline. The built-in outline is coarse, which shows on a tight rove around a bay or river. Any county or coastline GeoJSON for your area works.
- `inset_labels` adds place names to the local map.

## Example output

| Mid-rove | Summary |
|---|---|
| ![Mid-rove frame](examples/frame_mid_rove.png) | ![Summary frame](examples/frame_summary.png) |

## Legend

- **Coloured dots and arcs** are contacts, coloured by band.
- **A tree in a ring** is a park-to-park contact.
- **The pulsing dark dot** is where you are.
- The panel counts contacts per park and shows the UTC time of the log.

## Notes

- Map outlines come from [us-atlas](https://github.com/topojson/us-atlas) and [world-atlas](https://github.com/topojson/world-atlas) (Natural Earth / US Census data).
- Park data comes from the [POTA API](https://api.pota.app). Routes from `--roads` come from the public [OSRM](https://project-osrm.org) demo server, so please don't hammer it.
- Your `.adi` files are in `.gitignore`. Logs often contain other operators' names and street addresses, so think twice before committing them anywhere public.

73 de W3DAX
