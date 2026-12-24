// D3 runs without a browser. Only numbers and fixed labels enter this SVG.
const d3 = require("d3");
const fs = require("fs");
const rows = d3.csvParse(fs.readFileSync(__dirname + "/readings.csv", "utf8"));
const fields = ["Books", "Articles", "Reports"];
const x = d3.scaleLinear().domain([0, rows.length-1]).range([72,800]);
const y = d3.scaleLinear().domain([0,60]).range([414,96]);
const colors = ["#006c69","#bd461e","#3c5bb5"];
let svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="520" font-family="DejaVu Sans" font-size="17"><rect width="100%" height="100%" fill="white"/>';
svg += '<text x="38" y="52" font-size="28" font-weight="bold" fill="#122b40">Reading volume by collection</text>';
for (const tick of y.ticks(6)) {
  svg += `<path d="M72 ${y(tick)}h728" stroke="#dfe6ec"/><text x="30" y="${y(tick)+5}" fill="#45596c">${tick}</text>`;
}
fields.forEach((field,i) => {
  const line = d3.line().x((r,j)=>x(j)).y(r=>y(+r[field]));
  const end = +rows[rows.length-1][field];
  svg += `<path stroke="${colors[i]}" fill="none" stroke-width="4" d="${line(rows)}"/><text x="820" y="${y(end)+6}" fill="${colors[i]}">${field} · ${end}</text>`;
});
rows.forEach((r,i) => { svg += `<text x="${x(i)}" y="447" text-anchor="middle" fill="#45596c">M${i+1}</text>`; });
fs.writeFileSync("d3.svg",svg+'<text x="38" y="495" fill="#45596c">Source · Synthetic library data, documents per month</text></svg>');
