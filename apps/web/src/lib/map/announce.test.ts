import { describe, expect, it } from "vitest";

import { addedText, announcement, enterDelay } from "@/lib/map/announce";

describe("announcements", () => {
  it("announces new nodes as a batch", () => {
    expect(announcement(0, 12, "building")).toEqual({ text: "12 concepts added", announced: 12 });
    expect(addedText(1)).toBe("1 concept added");
  });

  it("says nothing when nothing is new", () => {
    expect(announcement(5, 5, "building")).toEqual({ text: null, announced: 5 });
  });

  it("announces the end once the map is done", () => {
    expect(announcement(5, 5, "done").text).toBe("Map ready.");
  });

  it("waves a stored map in with a capped stagger and a live map not at all", () => {
    expect(enterDelay(3, true)).toBe(54);
    expect(enterDelay(500, true)).toBe(700);
    expect(enterDelay(3, false)).toBe(0);
  });
});
