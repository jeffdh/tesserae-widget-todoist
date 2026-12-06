import assert from "node:assert/strict";
import test from "node:test";
import render from "../client.js";

function markup(cell, data) {
  const shadow = {};
  render(shadow, { cell, data });
  return shadow.innerHTML;
}

test("open tasks retain priority, due and project details and the compact count", () => {
  const data = {
    items: [{ content: "Feed <cat>", project: "Home", priority: 4, due: "today" }],
    overdue_count: 1,
    total: 3,
  };
  const list = markup({ options: {} }, data);
  assert.match(list, /Feed &lt;cat&gt;/);
  assert.match(list, /Home/);
  assert.match(list, /today/);
  assert.match(list, /3 OPEN/);
  assert.doesNotMatch(list, /data-widget-row/);
  const count = markup({ fragment: "count" }, data);
  assert.match(count, /class="count-num">3</);
  assert.match(count, /class="count-label">1 overdue</);
});

test("a checklist paints one target around the open row and counts all occurrences", () => {
  const cell = { options: { mode: "checklist", title: "Sam & Jo" } };
  const data = {
    total: 5, done: 2,
    rows: [{ title: "Feed <cat>", ref: "opaque" }, { title: "Walk dog", checked: true }],
  };
  const list = markup(cell, data);
  assert.match(list, /Sam &amp; Jo/);
  assert.match(list, /class="list-row [^"]*" data-widget-row="opaque">\s*<div class="list-lead">\s*<span aria-hidden="true">☐<\/span>\s*<span class="list-title">Feed &lt;cat&gt;<\/span>/);
  assert.equal(list.match(/data-widget-row/g).length, 1);
  assert.match(list, /<s>Walk dog<\/s>/);
  assert.match(list, /<progress [^>]*value="2" max="5"/);
  assert.doesNotMatch(markup({ options: { ...cell.options, progress: false } }, data), /<progress/);
  const count = markup({ ...cell, fragment: "count" }, data);
  assert.match(count, /class="count-num">3</);
  assert.doesNotMatch(count, /data-widget-row/);
});

test("stale and failed reads have distinct visible states", () => {
  const cell = { options: { mode: "checklist" } };
  assert.match(markup(cell, { rows: [], total: 0 }), /No tasks today/);
  const stale = markup(cell, { rows: [], stale: true });
  assert.match(stale, /Last available checklist/);
  assert.doesNotMatch(stale, /No tasks today/);
  assert.match(markup(cell, { error: "Checklist unavailable" }), /Checklist unavailable/);
});
