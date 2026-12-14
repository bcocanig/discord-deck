// Export the case STLs without a browser, using the designer's own code from index.html.
//
//   node case/export_stl.js                 defaults from the designer (the measured numbers)
//   node case/export_stl.js gap=28 etch=HI  override any field by its id
//
// Writes case/stl/deck-case.stl and case/stl/deck-lid.stl, oriented for printing
// (the same files the designer's download buttons give).
const fs = require("fs"), path = require("path");
const html = fs.readFileSync(path.join(__dirname, "index.html"), "utf8");
const cut = (from, to) => {
  const a = html.indexOf(from), b = html.indexOf(to, a);
  if (a < 0 || b < 0) throw new Error("index.html changed: can't find " + JSON.stringify(from));
  return html.slice(a, b);
};
// the field list (defaults) and the geometry + STL code; no page or 3D view
const src = cut("const GROUPS", "let vals") +
  cut("// ---------------------------------------------------------------- geometry", "let model = null") +
  "return { FIELDS, DEF, build, stl };";
const { FIELDS, DEF, build, stl } = new Function(src)();

const vals = { ...DEF };
for (const arg of process.argv.slice(2)) {
  const [k, ...rest] = arg.split("="), v = rest.join("=");
  if (!(k in DEF)) { console.error(`Unknown field "${k}". Fields: ${FIELDS.map(f => f[0]).join(", ")}`); process.exit(1); }
  vals[k] = typeof DEF[k] === "number" ? parseFloat(v) : v;
}
// same conversions as the page's rebuild(): far-edge-to-far-edge hole spans -> centres
const p = { ...vals };
p.holeX = (p.pcbW - (p.holeSX - p.holeD)) / 2; p.holeY = (p.pcbH - (p.holeSY - p.holeD)) / 2;
p.espSX = vals.espSX - p.espHoleD; p.espSY = vals.espSY - p.espHoleD;
const m = build(p);
for (const w of new Set(m.warns)) console.warn("Warning: " + w);

const out = path.join(__dirname, "stl");
fs.mkdirSync(out, { recursive: true });
const flat = m.th > 0;
const files = {
  "deck-case.stl": stl(m.shell, { map: q => [m.OW - q[0], q[1], -q[2]] }),
  "deck-lid.stl": stl(m.lid, { map: flat ? q => { const [x, Y, Z] = m.toDesk(q); return [x, -Z, Y]; } : q => [q[0], q[1], q[2] - m.zB] }),
};
for (const [name, buf] of Object.entries(files)) {
  fs.writeFileSync(path.join(out, name), Buffer.from(buf));
  console.log(`${name}: ${(buf.byteLength / 1024).toFixed(0)} KB`);
}
console.log(`Outside size ${m.OW.toFixed(1)} x ${m.OH.toFixed(1)} x ${m.OD.toFixed(1)} mm (case box, before the wedge)`);
