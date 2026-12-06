import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";

import { ProgressBar, countsText } from "./progress-bar";

const counts = { learned: 3, fading: 1, learning: 2, unknown: 4, total: 10 };

describe("progress bar", () => {
  test("says every count, Learned first and Unknown last", () => {
    render(<ProgressBar counts={counts} />);
    expect(screen.getByRole("img")).toHaveAccessibleName(
      "Learned 3, Fading 1, Learning 2, Unknown 4",
    );
    expect(countsText(counts)).toBe(
      "Learned 3, Fading 1, Learning 2, Unknown 4",
    );
  });

  test("draws a segment with a tooltip for each state that has concepts, in order", () => {
    const { container } = render(
      <ProgressBar counts={{ ...counts, fading: 0 }} />,
    );
    const segments = [...container.querySelectorAll("[title]")].map((e) =>
      e.getAttribute("title"),
    );
    expect(segments).toEqual(["Learned: 3", "Learning: 2", "Unknown: 4"]);
  });

  test("shows the counts below the bar", () => {
    const { container } = render(<ProgressBar counts={counts} />);
    const legend = [...container.querySelectorAll("li")].map(
      (e) => e.textContent,
    );
    expect(legend).toEqual([
      "3 Learned",
      "1 Fading",
      "2 Learning",
      "4 Unknown",
    ]);
  });

  test("an empty topic draws no segment", () => {
    const { container } = render(
      <ProgressBar
        counts={{ learned: 0, fading: 0, learning: 0, unknown: 0, total: 0 }}
      />,
    );
    expect(container.querySelectorAll("[title]")).toHaveLength(0);
  });
});
