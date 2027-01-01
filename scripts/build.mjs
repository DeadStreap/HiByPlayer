import { rm } from "node:fs/promises";
import { build } from "esbuild";

const outdir = "web/dist";

await rm(outdir, { recursive: true, force: true });

await Promise.all([
  build({
    entryPoints: ["web/src/main.js"],
    outfile: `${outdir}/app.js`,
    bundle: true,
    format: "esm",
    target: ["es2020"],
    minify: true,
    legalComments: "none",
  }),
  build({
    entryPoints: ["web/src/styles.css"],
    outfile: `${outdir}/app.css`,
    bundle: true,
    minify: true,
  }),
]);

console.log(`Build complete: ${outdir}/app.js, ${outdir}/app.css`);
