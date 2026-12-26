const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const js = ["animation-source.js","panetix-adapter.js"].map(file =>
    fs.readFileSync(path.join(__dirname, "../static/cartoons/js", file), "utf8")).join("\n");
const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64");
const headers = {"Content-Type":"image/png","X-Frame-Background":"#000000","X-Frame-Version":"v+1"};

function mount(fetch, url = "/frames/", apiVersion = "1.0") {
    const player = {
        ready:true, apiVersion,
        dataset:{url, count:"3", version:"v+1", width:"1", height:"1", fps:"12"},
        hasAttribute:() => true, addEventListener() {},
        async loadSource(value) { this.source = value; }
    };
    vm.runInNewContext(js, {
        document:{querySelectorAll:() => [player]}, location:new URL("https://site.test/"),
        matchMedia:() => ({matches:false}), Blob, URL, fetch
    });
    return player.source;
}

test("adapter validates API and origin before opening", () => {
    assert.equal(mount(null, "https://other.test/"), undefined);
    assert.equal(mount(null, "/frames/", "2.0"), undefined);
    assert.ok(mount(null, "/frames/", "1.10"));
});

test("revision and cancellation reach the frame endpoint", async () => {
    const controller = new AbortController();
    const src = mount(async (url, options) => {
        assert.equal(url.searchParams.get("version"), "v+1");
        assert.equal(url.searchParams.get("index"), "1");
        assert.equal(options.signal, controller.signal);
        assert.equal(options.redirect, "error");
        assert.equal(url.searchParams.get("purpose"),"view");
        return new Response(png, {headers});
    });
    const result = await src.getFrame(1, controller.signal);
    assert.equal(result.image.type,"image/png");
    assert.equal(result.background,"#000000");
    await assert.rejects(src.getFrame(3, controller.signal), {name:"RangeError"});
    controller.abort();
    await assert.rejects(src.getFrame(0, controller.signal), {name:"AbortError"});
});

test("missing, changed, empty, oversized and invalid responses reject", async () => {
    for (const [response, code] of [
        [new Response("", {status:409}), "SOURCE_CHANGED"],
        [new Response("", {status:404}), "FRAME_LOAD_FAILED"],
        [new Response("", {headers}), "FRAME_LOAD_FAILED"],
        [new Response("x", {headers:{...headers,"Content-Length":"33554433"}}), "LIMIT_EXCEEDED"],
        [new Response("x", {headers:{...headers,"Content-Type":"text/html"}}), "FRAME_LOAD_FAILED"],
        [new Response("x", {headers:{...headers,"X-Frame-Background":"red"}}), "FRAME_LOAD_FAILED"],
        [new Response(png, {headers:{...headers,"X-Frame-Version":"v2"}}), "SOURCE_CHANGED"],
        [new Response("bad png", {headers}), "FRAME_LOAD_FAILED"],
        [null, "FRAME_LOAD_FAILED"]
    ]) {
        const src = mount(async () => {
            if (!response) throw new TypeError("network");
            return response;
        });
        await assert.rejects(src.getFrame(1, new AbortController().signal), {code});
    }
});

test("cancelling one read leaves another consumer on the same revision", async () => {
    const first = new AbortController();
    const second = new AbortController();
    const src = mount(async (url, {signal}) => {
        if (signal === first.signal) return new Promise((resolve,reject) => {
            signal.addEventListener("abort", () => reject(signal.reason), {once:true});
        });
        return new Response(png, {headers});
    });
    const stopped = src.getFrame(0, first.signal);
    const live = src.getFrame(0, second.signal);
    first.abort();
    await assert.rejects(stopped, {name:"AbortError"});
    assert.equal((await live).image.size, png.length);
    assert.equal(second.signal.aborted, false);
});
