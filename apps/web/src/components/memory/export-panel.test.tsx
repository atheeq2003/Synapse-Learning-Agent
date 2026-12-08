import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";

import type { ExportStatus, Result } from "@/lib/api";

const fake = vi.hoisted(() => ({
  startExport: vi.fn(),
  exportStatus: vi.fn(),
}));
vi.mock("@/lib/api", async (original) => ({
  ...(await original<typeof import("@/lib/api")>()),
  api: () => fake,
}));

import { ExportPanel, FAILED_TEXT, PREPARING_TEXT } from "./export-panel";

const ID = "4b1c2d3e-0000-4000-8000-000000000042";
const status = (over: Partial<ExportStatus>): Result<ExportStatus> => ({
  ok: true,
  data: {
    id: ID,
    status: "queued",
    created_at: "2026-12-08T10:00:00Z",
    ...over,
  },
});
const LONG_WAIT = { timeout: 5000 };

beforeEach(() => {
  vi.resetAllMocks();
});

describe("Export everything", () => {
  test("shows the preparing text, then the download link with its expiry", async () => {
    fake.startExport.mockResolvedValue(status({ status: "queued" }));
    fake.exportStatus.mockResolvedValue(
      status({
        status: "ready",
        ready_at: "2026-12-08T10:01:00Z",
        expires_at: "2026-12-09T10:01:00Z",
      }),
    );
    render(<ExportPanel />);

    await userEvent.click(
      screen.getByRole("button", { name: "Export everything" }),
    );
    expect(await screen.findByText(PREPARING_TEXT)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Export everything" }),
    ).toBeDisabled();

    const link = await screen.findByRole(
      "link",
      { name: "Download your archive" },
      LONG_WAIT,
    );
    expect(link).toHaveAttribute(
      "href",
      expect.stringMatching(new RegExp(`/v1/exports/${ID}/download$`)),
    );
    expect(screen.getByText(/Link expires/)).toBeInTheDocument();
    expect(fake.exportStatus).toHaveBeenCalledWith(ID);
  });

  test("an archive that did not finish says so and offers another try", async () => {
    fake.startExport.mockResolvedValue(status({ status: "queued" }));
    fake.exportStatus.mockResolvedValue(status({ status: "failed" }));
    render(<ExportPanel />);

    await userEvent.click(
      screen.getByRole("button", { name: "Export everything" }),
    );
    expect(await screen.findByRole("alert", {}, LONG_WAIT)).toHaveTextContent(
      FAILED_TEXT,
    );
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
    expect(screen.queryByRole("link")).toBeNull();
  });

  test("an expired archive offers no link", async () => {
    fake.startExport.mockResolvedValue(status({ status: "expired" }));
    render(<ExportPanel />);

    await userEvent.click(
      screen.getByRole("button", { name: "Export everything" }),
    );
    expect(
      await screen.findByText(/This export has expired/),
    ).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
    expect(fake.exportStatus).not.toHaveBeenCalled();
  });

  test("a refused request shows the failure and the button stays usable", async () => {
    fake.startExport.mockResolvedValue({
      ok: false,
      code: "network_error",
      retryAfter: null,
      status: 0,
    });
    render(<ExportPanel />);

    await userEvent.click(
      screen.getByRole("button", { name: "Export everything" }),
    );
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Export everything" }),
    ).toBeEnabled();
  });

  test("a failed status check lets the learner ask again", async () => {
    fake.startExport.mockResolvedValue(status({ status: "queued" }));
    fake.exportStatus.mockResolvedValue({
      ok: false,
      code: "network_error",
      retryAfter: null,
      status: 0,
    });
    render(<ExportPanel />);

    await userEvent.click(
      screen.getByRole("button", { name: "Export everything" }),
    );
    expect(await screen.findByRole("alert", undefined, LONG_WAIT)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Export everything" }),
    ).toBeEnabled();
  });
});
