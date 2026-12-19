import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ScheduleForm } from "./ScheduleForm";

vi.mock("../../hooks/useSourceCatalog", () => ({
  useSourceCatalog: () => ({ data: undefined }),
}));

vi.mock("../../components/ui/TargetSelectDropdown", () => ({
  TargetSelectDropdown: ({
    value,
    disabled,
    onChange,
  }: {
    value: string[];
    disabled?: boolean;
    onChange: (values: string[]) => void;
  }) => (
    <select
      aria-label="Targets"
      multiple
      disabled={disabled}
      value={value}
      onChange={(e) => onChange(Array.from(e.target.selectedOptions).map((o) => o.value))}
    >
      <option value="Plex">Plex</option>
      <option value="Jellyfin">Jellyfin</option>
    </select>
  ),
}));

function fillForm(container: HTMLElement, url: string, name: string) {
  fireEvent.change(container.querySelector("#schedule-source-url") as HTMLInputElement, {
    target: { value: url },
  });
  fireEvent.change(container.querySelector("#schedule-name") as HTMLInputElement, {
    target: { value: name },
  });
}

function fieldValues(container: HTMLElement) {
  return {
    url: (container.querySelector("#schedule-source-url") as HTMLInputElement).value,
    name: (container.querySelector("#schedule-name") as HTMLInputElement).value,
  };
}

describe("ScheduleForm submit contract", () => {
  it("preserves entered values when the parent reports failure (false)", async () => {
    const onSubmit = vi.fn(async () => false);
    const { container } = render(<ScheduleForm onSubmit={onSubmit} />);
    fillForm(container, "https://music.example.com/playlist?list=1", "My Mix");

    fireEvent.submit(container.querySelector("form") as HTMLFormElement);

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(fieldValues(container)).toEqual({
      url: "https://music.example.com/playlist?list=1",
      name: "My Mix",
    });
  });

  it("preserves entered values when the submit handler rejects", async () => {
    const onSubmit = vi.fn(async () => {
      throw new Error("server rejected");
    });
    const { container } = render(<ScheduleForm onSubmit={onSubmit} />);
    fillForm(container, "https://music.example.com/playlist?list=2", "Other Mix");

    fireEvent.submit(container.querySelector("form") as HTMLFormElement);

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(fieldValues(container)).toEqual({
      url: "https://music.example.com/playlist?list=2",
      name: "Other Mix",
    });
  });

  it("resets the form only after a successful submit (true)", async () => {
    const onSubmit = vi.fn(async () => true);
    const { container } = render(<ScheduleForm onSubmit={onSubmit} />);
    fillForm(container, "https://music.example.com/playlist?list=3", "Done Mix");

    fireEvent.submit(container.querySelector("form") as HTMLFormElement);

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(fieldValues(container).name).toBe(""));
    expect(fieldValues(container).url).toBe("");
  });
});

describe("ScheduleForm prefill stability", () => {
  const onSubmit = vi.fn(async () => true);

  it("does not snap-reset edits when a fresh-but-equal prefill object arrives", () => {
    const prefill = {
      sourceUrl: "https://music.example.com/playlist?list=9",
      playlistName: "Original Name",
    };
    const { container, rerender } = render(<ScheduleForm onSubmit={onSubmit} prefill={prefill} />);
    expect(fieldValues(container).name).toBe("Original Name");

    fireEvent.change(container.querySelector("#schedule-name") as HTMLInputElement, {
      target: { value: "User Edits" },
    });

    // New object identity, same values (what the Explore modal used to pass
    // on every parent render).
    rerender(<ScheduleForm onSubmit={onSubmit} prefill={{ ...prefill }} />);
    expect(fieldValues(container).name).toBe("User Edits");
  });

  it("applies a genuinely new prefill (different values)", () => {
    const { container, rerender } = render(
      <ScheduleForm
        onSubmit={onSubmit}
        prefill={{ sourceUrl: "https://a.example/1", playlistName: "First" }}
      />,
    );
    fireEvent.change(container.querySelector("#schedule-name") as HTMLInputElement, {
      target: { value: "Edited" },
    });

    rerender(
      <ScheduleForm
        onSubmit={onSubmit}
        prefill={{ sourceUrl: "https://a.example/2", playlistName: "Second" }}
      />,
    );

    expect(fieldValues(container)).toEqual({ url: "https://a.example/2", name: "Second" });
    expect(screen.getByRole("button", { name: "Add" })).toBeInTheDocument();
  });
});
