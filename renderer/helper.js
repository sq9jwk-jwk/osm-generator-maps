#!/usr/bin/env node
// Render helper for the "maplibre" engine: a long-lived MapLibre Native process
// driven by the Python worker (backend/app/render/maplibre_native.py).
//
// Protocol on stdin/stdout, both directions, one frame per message:
//   u32 BE header length | header (JSON, UTF-8) | u32 BE payload length | payload
//
// Python -> helper:
//   {cmd:"load", style:{...}, ratio:2}             -> {type:"ok"}
//   {cmd:"render", zoom, center:[lon,lat], width, height}
//                                                   -> {type:"img", width, height} + raw RGBA
//   {cmd:"res", rid, status}  + payload            (answer to a resource request)
// helper -> Python, while loading or rendering:
//   {type:"req", rid, url, kind}                   resource request (tile, glyphs, sprite...)
//   {type:"err", message}                          the command failed
//
// The helper never touches the disk or the network: every resource comes from Python.
"use strict";

const mbgl = require("@maplibre/maplibre-gl-native");

mbgl.on("message", (msg) => {
  if (msg.severity === "ERROR" || msg.severity === "WARNING") {
    process.stderr.write(`[mbgl ${msg.severity}] ${msg.class}: ${msg.text}\n`);
  }
});

let map = null;
let ratio = 1;
let nextRid = 1;
const pending = new Map(); // rid -> callback of the resource request

function send(header, payload) {
  const h = Buffer.from(JSON.stringify(header), "utf8");
  const p = payload || Buffer.alloc(0);
  const hl = Buffer.alloc(4);
  hl.writeUInt32BE(h.length, 0);
  const pl = Buffer.alloc(4);
  pl.writeUInt32BE(p.length, 0);
  process.stdout.write(Buffer.concat([hl, h, pl, p]));
}

function fail(err) {
  send({ type: "err", message: String((err && err.message) || err) });
}

function request(req, callback) {
  const rid = nextRid++;
  pending.set(rid, callback);
  send({ type: "req", rid, url: req.url, kind: req.kind });
}

function handle(header, payload) {
  switch (header.cmd) {
    case "res": {
      const cb = pending.get(header.rid);
      pending.delete(header.rid);
      if (!cb) return;
      if (header.status === 200) cb(null, { data: payload });
      else if (header.status === 204) cb(); // no content: empty tile
      else cb(new Error(`HTTP ${header.status}`));
      return;
    }
    case "load":
      try {
        if (map) map.release();
        ratio = header.ratio || 1;
        map = new mbgl.Map({ request, ratio, mode: "static" });
        map.load(header.style);
        send({ type: "ok" });
      } catch (err) {
        fail(err);
      }
      return;
    case "render":
      if (!map) return fail("style not loaded");
      map.render(
        { zoom: header.zoom, center: header.center, width: header.width, height: header.height },
        (err, buffer) => {
          if (err) return fail(err);
          send(
            {
              type: "img",
              width: Math.round(header.width * ratio),
              height: Math.round(header.height * ratio),
            },
            Buffer.from(buffer.buffer, buffer.byteOffset, buffer.byteLength),
          );
        },
      );
      return;
    case "quit":
      if (map) map.release();
      process.exit(0);
    default:
      fail(`unknown command: ${header.cmd}`);
  }
}

// Frame parser over stdin.
let buf = Buffer.alloc(0);
process.stdin.on("data", (chunk) => {
  buf = buf.length ? Buffer.concat([buf, chunk]) : chunk;
  for (;;) {
    if (buf.length < 4) return;
    const hl = buf.readUInt32BE(0);
    if (buf.length < 4 + hl + 4) return;
    const pl = buf.readUInt32BE(4 + hl);
    if (buf.length < 8 + hl + pl) return;
    const header = JSON.parse(buf.subarray(4, 4 + hl).toString("utf8"));
    const payload = Buffer.from(buf.subarray(8 + hl, 8 + hl + pl));
    buf = buf.subarray(8 + hl + pl);
    handle(header, payload);
  }
});
process.stdin.on("end", () => process.exit(0));
