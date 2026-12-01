import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { SummaryCard } from "./SummaryCard";

describe("SummaryCard", () => {
  it("クリックできるカードは button としてフォーカスできる", () => {
    const html = renderToStaticMarkup(
      createElement(SummaryCard, { title: "Motions", value: 3, onClick: () => {} }),
    );

    assert.match(html, /role="button"/);
    assert.match(html, /tabindex="0"/);
    assert.match(html, /aria-label="Motions を開く"/);
    assert.match(html, /summary-card-clickable/);
  });

  it("読み込み中でもボタンに名前がある", () => {
    const html = renderToStaticMarkup(
      createElement(SummaryCard, {
        title: "Recent Logs",
        value: 0,
        onClick: () => {},
        loading: true,
      }),
    );

    assert.match(html, /role="button"/);
    assert.match(html, /aria-label="Recent Logs を開く"/);
  });

  it("onClick が無いカードは button にしない", () => {
    const html = renderToStaticMarkup(
      createElement(SummaryCard, { title: "Motions", value: 3 }),
    );

    assert.doesNotMatch(html, /role="button"/);
    assert.doesNotMatch(html, /tabindex=/);
    assert.doesNotMatch(html, /aria-label=/);
    assert.doesNotMatch(html, /summary-card-clickable/);
  });
});
