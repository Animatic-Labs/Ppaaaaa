const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname,"../..");
function resolveComponent(name) {
    return path.join(root,"components",name,"web","ppaaaaa.js");
}
const editorPath=resolveComponent("AnimateFX");
const playerPath=resolveComponent("Panetix");
const {components}=require("../../components.json");
const editorVersion=components.AnimateFX.tag.slice(1);
const playerVersion=components.Panetix.tag.slice(1);
const formatVersion=editorVersion.split(".").slice(0,2).join(".");
test("Animate FX and Panetix use identical codecs",()=>{
    assert.deepEqual(fs.readFileSync(editorPath),fs.readFileSync(playerPath));
});
test("Panetix plays the file created by Animate FX", async()=>{
    const editor=require(editorPath),player=require(playerPath);
    const blob=editor.fromDataURL("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=");
    const source={title:"Мульт",description:"Тест",tags:["a"],fps:15,width:1,height:1,
        frame_backgrounds:["#000000","#ffffff"]};
    const editorInfo={name:"Test editor",version:editorVersion};
    const file=await editor.exportFile(source,[blob,blob],editorInfo);
    const result=await player.importFile(file,playerVersion);
    assert.deepEqual(result.metadata.editor,editorInfo);
    assert.equal(result.metadata.format_version,formatVersion);
    for(const key of Object.keys(source)) assert.deepEqual(result.metadata[key],source[key]);
    assert.equal(result.frames.length,2);
    assert.deepEqual(Buffer.from(await result.frames[1].arrayBuffer()),Buffer.from(await blob.arrayBuffer()));
});
