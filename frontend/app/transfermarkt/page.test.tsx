import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import TransfermarketPage from "./page";
import type { TransferMarketResponse } from "@/lib/api/types";

const mocks = vi.hoisted(() => ({ getTransfermarket: vi.fn(), params: new URLSearchParams() }));
vi.mock("next/navigation", () => ({ useSearchParams: () => mocks.params }));
vi.mock("@/lib/api/transfermarket", () => ({ getTransfermarket: mocks.getTransfermarket }));

beforeEach(() => { vi.resetAllMocks(); mocks.params = new URLSearchParams(); });
afterEach(cleanup);

it("loads listed players on each page and ignores an outdated response", async () => {
  let resolveFirst!: (result: TransferMarketResponse) => void;
  mocks.getTransfermarket.mockImplementation(({ offset }: { offset: number }) => offset === 0
    ? new Promise<TransferMarketResponse>((resolve) => { resolveFirst = resolve; })
    : Promise.resolve({ items: [], snapshot_date: "2026-01-02", limit: 25, offset, total: 26 }));
  const view = render(<TransfermarketPage/>);
  mocks.params = new URLSearchParams("offset=25");
  view.rerender(<TransfermarketPage/>);
  expect(await screen.findByText("Keine Angebote auf dieser Seite")).toBeInTheDocument();
  expect(mocks.getTransfermarket).toHaveBeenLastCalledWith({ limit: 25, offset: 25, listed: true });
  expect(screen.getByRole("link", { name: "Zurück" })).toHaveAttribute("href", "/transfermarkt?offset=0");
  await act(async () => resolveFirst({ items: [], snapshot_date: null, limit: 25, offset: 0, total: 0 }));
  expect(screen.queryByText("Noch keine Transfermarktdaten vorhanden")).not.toBeInTheDocument();
});

it("renders a listed player and follows pagination", async () => {
  mocks.getTransfermarket.mockResolvedValue({
    items: [{ player_id: 7, player_name: "Testspieler", position: "ST", club_name: "FC Test",
      team_id: null, team_name: null, total_points: 10, current_value_eur: 1000,
      snapshot_date: "2026-01-02", listed: true, price_eur: 1100, owner_name: null }],
    snapshot_date: "2026-01-02", limit: 25, offset: 0, total: 26,
  });
  render(<TransfermarketPage/>);
  expect(await screen.findByRole("link", { name: "Testspieler" })).toHaveAttribute("href", "/spieler/7?from=transfermarkt");
  expect(screen.getByText("FC Test")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Weiter" })).toHaveAttribute("href", "/transfermarkt?offset=25");
});
