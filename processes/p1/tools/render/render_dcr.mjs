// Render DCR graphs to PDF with processdoctor.compute.dtu.dk's own editor (DCR-JS), so the pictures are the
// course tool's drawing, with no styling of our own.
//
//   cd tools/render && npm install && node render_dcr.mjs ../../models/to-be/*.rules.editor.xml
//
// Takes the editor's own format (<name>.editor.xml, with the arrows' routes) or DCR Solutions XML
// (<name>.dcr.xml, which the editor lays out itself), and writes <name>.dcr.pdf next to it, one A4 landscape page. Opens the site in headless
// Chrome (CHROME to point elsewhere), so it needs the network. The file is copied to the temp folder first:
// macOS does not let a Chrome started from a script read ~/Documents, and the upload then fails without an error.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import puppeteer from "puppeteer-core";

const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const SITE = "https://processdoctor.compute.dtu.dk";
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function render(browser, file) {
  const page = await browser.newPage();
  await page.setViewport({ width: 1600, height: 1000 });
  await page.goto(SITE, { waitUntil: "networkidle2", timeout: 60000 });
  const [modeling] = await page.$$("xpath/.//*[normalize-space(text())='Modeling']");
  await modeling.click();
  await wait(1500);
  // the menu (top right), its Open entry, then the hidden file input behind "Open DCR Solution XML"
  await page.mouse.click(1570, 30);
  await wait(800);
  const [open] = await page.$$("xpath/.//*[normalize-space(text())='Open']");
  await open.click();
  await wait(800);
  const kind = file.endsWith(".editor.xml") ? "Open Editor XML" : "Open DCR Solution XML";
  const [label] = await page.$$(`xpath/.//label[normalize-space(.)='${kind}']`);
  const copy = path.join(os.tmpdir(), path.basename(file));
  fs.copyFileSync(file, copy);
  await (await label.evaluateHandle((l) => l.control)).uploadFile(copy);
  await page.waitForFunction(() => document.querySelectorAll(".djs-element").length > 1, { timeout: 20000 });
  await wait(1000);
  fs.unlinkSync(copy);

  // keep only the canvas, cropped to the graph, on an A4 landscape page
  await page.evaluate(() => {
    const container = document.querySelector(".djs-container");
    container.querySelectorAll(".djs-palette").forEach((e) => e.remove());  // the editor's tool palette
    const svg = container.querySelector("svg");
    const viewport = svg.querySelector(".viewport");
    viewport.removeAttribute("transform");
    const b = viewport.getBBox();
    svg.setAttribute("viewBox", `${b.x - 20} ${b.y - 20} ${b.width + 40} ${b.height + 40}`);
    svg.setAttribute("width", "100%");
    svg.setAttribute("height", "100%");
    container.style.cssText = "width: 277mm; height: 190mm; position: static;";
    document.body.replaceChildren(container);
    const style = document.createElement("style");
    style.textContent = "@page { size: A4 landscape; margin: 10mm; } html, body { margin: 0; background: #fff; }";
    document.head.append(style);
  });
  const out = file.replace(/\.(editor|dcr)\.xml$/, "") + ".dcr.pdf";
  await page.pdf({ path: out, preferCSSPageSize: true, printBackground: true });
  await page.close();
  return out;
}

const files = process.argv.slice(2);
if (!files.length) {
  console.error("usage: node render_dcr.mjs <graph.dcr.xml> ...");
  process.exit(2);
}
const browser = await puppeteer.launch({ executablePath: CHROME, headless: true });
try {
  for (const f of files) console.log("wrote", path.relative(process.cwd(), await render(browser, f)));
} finally {
  await browser.close();
}
