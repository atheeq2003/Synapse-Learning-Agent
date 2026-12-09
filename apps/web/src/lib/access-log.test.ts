import { describe, expect, test } from "vitest";

import { eventText, resultText, timeText } from "./access-log";

describe("access log wording", () => {
  test("names the export events in plain words", () => {
    expect(eventText("export_requested")).toBe("Export requested");
    expect(eventText("export_downloaded")).toBe("Export downloaded");
  });

  test("an unknown event shows as Other event", () => {
    expect(eventText("made_up_event")).toBe("Other event");
    expect(eventText("constructor")).toBe("Other event");
  });

  test("results read in plain words", () => {
    expect(resultText("success")).toBe("Succeeded");
    expect(resultText("failure")).toBe("Failed");
    expect(resultText("weird")).toBe("Other result");
  });

  test("a time that does not parse reads Unknown time", () => {
    expect(timeText("not a date")).toBe("Unknown time");
    expect(timeText("2026-12-09T10:00:00Z")).not.toBe("Unknown time");
  });
});
