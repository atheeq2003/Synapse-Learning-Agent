import { describe, expect, test } from "vitest";

import { directionOf, nearestNode } from "@/lib/map/keyboard";

const at = (ref: string, x: number, y: number) => ({ ref, x, y });

describe("directionOf", () => {
  test("maps the four arrow keys and ignores others", () => {
    expect(directionOf("ArrowUp")).toBe("up");
    expect(directionOf("ArrowDown")).toBe("down");
    expect(directionOf("ArrowLeft")).toBe("left");
    expect(directionOf("ArrowRight")).toBe("right");
    expect(directionOf("Enter")).toBeNull();
  });
});

describe("nearestNode", () => {
  const from = at("a", 0, 0);

  test("picks the node ahead in the pressed direction", () => {
    const others = [at("right", 200, 0), at("left", -200, 0), at("below", 0, 200), at("above", 0, -200)];
    expect(nearestNode(from, others, "right")).toBe("right");
    expect(nearestNode(from, others, "left")).toBe("left");
    expect(nearestNode(from, others, "down")).toBe("below");
    expect(nearestNode(from, others, "up")).toBe("above");
  });

  test("a node straight ahead beats a nearer one off to the side", () => {
    const others = [at("diagonal", 100, 150), at("straight", 260, 0)];
    expect(nearestNode(from, others, "right")).toBe("straight");
  });

  test("nodes behind or level with the origin do not count", () => {
    const others = [at("behind", -50, 0), at("level", 0, 0)];
    expect(nearestNode(from, others, "right")).toBeNull();
  });

  test("the origin itself is never chosen, and an empty list has no answer", () => {
    expect(nearestNode(from, [from], "right")).toBeNull();
    expect(nearestNode(from, [], "down")).toBeNull();
  });

  test("ties keep the first node given", () => {
    const others = [at("first", 100, 0), at("second", 100, 0)];
    expect(nearestNode(from, others, "right")).toBe("first");
  });
});
