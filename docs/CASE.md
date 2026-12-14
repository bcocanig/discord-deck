# The case

## Ready-to-print files

[`case/stl/deck-case.stl`](../case/stl/deck-case.stl) and [`case/stl/deck-lid.stl`](../case/stl/deck-lid.stl)
are made from the measured boards in this build (81 x 50 mm display with 69 x 50 mm glass, 30-pin
ESP32), with the default style: "DECK" etched on the front, waves on the sides, a sound wave
under the screen and a diamond tread. They're already turned the right way up for printing.

| File | Footprint on the bed | Height | Volume |
|---|---|---|---|
| deck-case.stl | 88 x 88 mm | 41 mm | 79 cm³ |
| deck-lid.stl | 88 x 58 mm | 46 mm | 127 cm³ |

Different boards or style? Change the numbers in the designer below and download, or regenerate
from the command line with Node.js (any field id from the designer can be overridden):

```powershell
node case\export_stl.js
node case\export_stl.js gap=28 etch=HELLO sides=plain
```

Each part is several overlapping solids, the way the designer builds it. PrusaSlicer, Cura,
Bambu Studio and OrcaSlicer merge them automatically when slicing.

## The designer

`case/index.html` is a parametric case designer. Open it in a browser (it loads three.js from
cdnjs, so it needs an internet connection), type in your caliper measurements, spin the 3D
model, and download two STL files: the case and the back lid.

## What it makes

- A **rounded wedge** that holds the screen at 45 degrees (change "Screen lean"), sitting flat
  on the desk. Poking the screen pushes it into the desk, not over.
- The glass sits **flush** with the front, so your finger reaches every corner.
- The display screws onto four posts behind the glass; the ESP32 screws onto four posts on the
  back lid with its pins facing the screen.
- The **USB cable leaves through the top**: the ESP32 stands upright at the end away from the
  display's pin header, with a slot through the curved back.
- The lid is a friction fit (a lip that plugs into the walls), so you can open it again.
- Style options: an etched word above the screen (default "DECK"), raised waves or speed lines
  on the sides, a sound-wave or vent pattern on the panel below the screen, and a diamond or
  rib tread underneath so it doesn't slide.

## Measuring

Every field explains what to measure when you click it. A few that are easy to get wrong:

- **Mounting holes** are measured "far edge to far edge": put the caliper's inside jaws into two
  holes and open them until they press the outer sides. The designer works out the centres.
- **Glass stack thickness** is from the front of the red board to the front of the glass.
- **Space for wires**: the jumper plugs are about 14 mm long plus 2.5 mm of plastic at the pin
  base. The designer warns you if they won't fit.

The warnings list under the 3D view flags anything that won't fit or won't print.

## Printing

- Print the **case face down** (the screen opening on the bed). The etched word prints first and
  comes out crisp, so get the first layer right. The top of the curved back may need supports;
  your slicer will show it.
- Print the **lid standing on its flat bottom** (the tread on the bed). It needs no supports.
- PLA or PETG, 0.2 mm layers, 3 walls, 15-20% infill.
- The edges come out sharp; a light sand rounds them off.
- Glass and boards: drop the display in face first, screw it to the front posts with M2 screws,
  screw the ESP32 to the lid posts, plug the jumpers in, and press the lid in.

The current design was settled but hasn't been printed yet, so treat the first print as a
test fit.
