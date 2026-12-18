import { build } from "esbuild";
import { copyFile, mkdir, rm, writeFile } from "node:fs/promises";

const { outputFiles } = await build({
  entryPoints: ["src/app.js", "src/theme.js", "src/style.css"],
  bundle: true,
  splitting: true,
  format: "esm",
  target: "es2022",
  charset: "utf8",
  minify: true,
  outdir: "dist/src",
  write: false,
});

// Only replace generated assets after the whole build succeeds.
await rm("dist/src", { recursive: true, force: true });
await mkdir("dist/src", { recursive: true });
for (const file of outputFiles) await writeFile(file.path, file.contents);
for (const file of ["index.html", "LICENSE"]) await copyFile(file, "dist/" + file);
console.log("Built dist/ — deploy with any static web server.");
