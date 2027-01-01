const esbuild = require("esbuild");
const fs = require("node:fs");
const result = esbuild.buildSync({
  entryPoints: ["editor.js"],
  bundle: true,
  minify: true,
  write: false,
  legalComments: "inline",
  metafile: true,
});
fs.writeFileSync("../static/wiki/editor.js", result.outputFiles[0].contents);
const notices = new Set();
for (const path of Object.keys(result.metafile.inputs)) {
  const dir = path.match(/^node_modules\/(?:@[^/]+\/)?[^/]+/)?.[0];
  if (!dir) continue;
  for (const file of fs
    .readdirSync(dir)
    .filter((f) => /^licen[cs]e(\.md|\.txt)?$/i.test(f))) {
    notices.add(
      dir.slice(13) + "\n" + fs.readFileSync(dir + "/" + file, "utf8").trim(),
    );
  }
}
fs.writeFileSync(
  "../static/wiki/licenses.txt",
  [...notices].join("\n\n") + "\n",
);
