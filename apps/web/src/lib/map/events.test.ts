import { describe, expect, it } from "vitest";

import { parseEvent } from "@/lib/map/events";

describe("parseEvent", () => {
  it("reads a known version 1 event", () => {
    expect(parseEvent('{"v":1,"type":"map.reset"}')).toEqual({ v: 1, type: "map.reset" });
  });

  it.each([
    ["not json", "{"],
    ["a number", "3"],
    ["null", "null"],
    ["another version", '{"v":2,"type":"map.reset"}'],
    ["an unknown type", '{"v":1,"type":"map.other"}'],
  ])("gives null for %s", (_name, data) => {
    expect(parseEvent(data)).toBeNull();
  });
});
