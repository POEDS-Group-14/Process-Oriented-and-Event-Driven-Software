// Render BPMN and DMN models to SVG and PNG with the bpmn-io viewers, the same rendering Camunda Modeler uses,
// so the pictures look like the models do in the Modeler, with no styling of our own.
//
//   cd tools/render && npm install && node render.mjs ../../models/to-be/*.bpmn ../../models/to-be/*.dmn
//
// Writes next to each model: <name>.svg and <name>.png (BPMN diagram or DRD), for a DMN file one
// <name>.<decision id>.png per decision table, and a PDF for the hand-in (<name>.pdf of the diagram; <name>.dmn.pdf of a DMN
// file, the DRD followed by one page per table). --pdf-only writes just the PDFs and leaves the pictures.
// Needs Google Chrome (CHROME to point elsewhere).
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import puppeteer from "puppeteer-core";

const require = createRequire(import.meta.url);
const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const asset = (p) => fs.readFileSync(require.resolve(p), "utf8");

const BPMN = { js: asset("bpmn-js/dist/bpmn-viewer.production.min.js"),
  css: ["bpmn-js/dist/assets/diagram-js.css", "bpmn-js/dist/assets/bpmn-js.css"].map(asset).join("\n") };
const DMN = { js: asset("dmn-js/dist/dmn-viewer.production.min.js"),
  css: ["dmn-js/dist/assets/diagram-js.css", "dmn-js/dist/assets/dmn-js-shared.css",
    "dmn-js/dist/assets/dmn-js-drd.css", "dmn-js/dist/assets/dmn-js-decision-table.css",
    "dmn-js/dist/assets/dmn-font/css/dmn-embedded.css"].map(asset).join("\n") };

const page_html = (lib) => `<!doctype html><html><head><meta charset="utf-8"><style>${lib.css}
  body { margin: 0; background: #fff; font-family: Arial, sans-serif; } #c { width: 4000px; height: 3000px; }
  </style><script>${lib.js}</script></head><body><div id="c"></div></body></html>`;

async function svgToPng(page, svg, out) {
  await page.setContent(`<!doctype html><html><body style="margin:0;background:#fff">${svg}</body></html>`);
  const el = await page.$("svg");
  await el.screenshot({ path: out, omitBackground: false });
}

// A4 landscape, one item per page, each scaled to fit: an SVG stays vector, a PNG path is embedded
async function writePdf(browser, items, out) {
  const page = await browser.newPage();
  const body = items.map((it) => `<div class="p">${it.startsWith("<") ? it
    : `<img src="data:image/png;base64,${fs.readFileSync(it).toString("base64")}">`}</div>`).join("");
  await page.setContent(`<!doctype html><html><head><style>
    @page { size: A4 landscape; margin: 10mm; } body { margin: 0; }
    .p { width: 277mm; height: 190mm; display: flex; align-items: center; justify-content: center; break-after: page; }
    .p:last-child { break-after: auto; }
    .p svg, .p img { max-width: 100%; max-height: 100%; width: auto; height: auto; }
    </style></head><body>${body}</body></html>`);
  // saveSVG gives width/height in px; with a viewBox the CSS above can scale it down
  await page.evaluate(() => document.querySelectorAll(".p svg").forEach((s) => {
    if (!s.getAttribute("viewBox")) s.setAttribute("viewBox", `0 0 ${s.getAttribute("width")} ${s.getAttribute("height")}`);
    s.removeAttribute("width"); s.removeAttribute("height"); s.style.width = "100%"; s.style.height = "100%";
  }));
  await page.pdf({ path: out, preferCSSPageSize: true, printBackground: true });
  await page.close();
  return out;
}

const PDF_ONLY = process.argv.includes("--pdf-only");

async function renderBpmn(browser, file) {
  const page = await browser.newPage();
  await page.setViewport({ width: 4000, height: 3000, deviceScaleFactor: 2 });
  await page.setContent(page_html(BPMN));
  const svg = await page.evaluate(async (xml) => {
    const viewer = new BpmnJS({ container: "#c" });
    await viewer.importXML(xml);
    return (await viewer.saveSVG()).svg;
  }, fs.readFileSync(file, "utf8"));
  const base = file.replace(/\.bpmn$/, "");
  await page.close();
  const pdf = await writePdf(browser, [svg], base + ".pdf");
  if (PDF_ONLY) return [pdf];
  fs.writeFileSync(base + ".svg", svg);
  const png = await browser.newPage();
  await svgToPng(png, svg, base + ".png");
  await png.close();
  return [base + ".svg", base + ".png", pdf];
}

async function renderDmn(browser, file) {
  const page = await browser.newPage();
  await page.setViewport({ width: 2400, height: 3000, deviceScaleFactor: 2 });
  await page.setContent(page_html(DMN));
  const xml = fs.readFileSync(file, "utf8");
  const { svg, decisions } = await page.evaluate(async (xml) => {
    window.viewer = new DmnJS({ container: "#c" });
    await viewer.importXML(xml);
    const drd = viewer.getViews().find((v) => v.type === "drd");
    await viewer.open(drd);
    const svg = (await viewer.getActiveViewer().saveSVG()).svg;
    const decisions = viewer.getViews().filter((v) => v.type === "decisionTable").map((v) => v.element.id);
    return { svg, decisions };
  }, xml);
  const base = file.replace(/\.dmn$/, "");
  const written = PDF_ONLY ? [] : [base + ".svg", base + ".png"];
  const tables = [];
  if (!PDF_ONLY) fs.writeFileSync(base + ".svg", svg);
  for (const id of decisions) {
    await page.evaluate(async (id) => {
      await viewer.open(viewer.getViews().find((v) => v.element.id === id));
    }, id);
    // just the table and its header, without the viewer's "View DRD" button or the empty page below
    const clip = await page.evaluate(() => {
      document.querySelectorAll(".view-drd").forEach((e) => (e.style.display = "none"));
      const boxes = [".decision-table-properties", ".tjs-table"].map((q) => document.querySelector(q).getBoundingClientRect());
      const x = Math.min(...boxes.map((b) => b.left)), y = Math.min(...boxes.map((b) => b.top));
      return { x, y, width: Math.max(...boxes.map((b) => b.right)) - x + 1, height: Math.max(...boxes.map((b) => b.bottom)) - y + 1 };
    });
    const out = PDF_ONLY ? path.join(os.tmpdir(), `${path.basename(base)}.${id}.png`) : `${base}.${id}.png`;
    await page.screenshot({ path: out, clip });
    tables.push(out);
    if (!PDF_ONLY) written.push(out);
  }
  if (!PDF_ONLY) await svgToPng(page, svg, base + ".png");
  await page.close();
  written.push(await writePdf(browser, [svg, ...tables], base + ".dmn.pdf"));  // a .bpmn can share the base name
  if (PDF_ONLY) tables.forEach((t) => fs.unlinkSync(t));
  return written;
}

const files = process.argv.slice(2).filter((a) => a !== "--pdf-only");
if (!files.length) {
  console.error("usage: node render.mjs <model.bpmn|model.dmn> ...");
  process.exit(2);
}
const browser = await puppeteer.launch({ executablePath: CHROME, headless: true });
try {
  for (const f of files) {
    if (f.endsWith(".processdoctor.bpmn")) continue; // same picture as the executable model
    const out = f.endsWith(".dmn") ? await renderDmn(browser, f) : await renderBpmn(browser, f);
    out.forEach((o) => console.log("wrote", path.relative(process.cwd(), o)));
  }
} finally {
  await browser.close();
}
