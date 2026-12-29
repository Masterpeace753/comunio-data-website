import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { PlayerTable, TransferTable } from "./DataTables";

afterEach(cleanup);

describe("PlayerTable", () => {
  it("shows club and Comunio team separately and links the player name", () => {
    render(<PlayerTable items={[
      { id: 7, comunio_player_id: 100, name: "Testspieler", position: "ST",
        club_name: "FC Bayern München", team_id: 2, team_name: "Mein Team", current_value_eur: 1250000, total_points: 18 },
      { id: 8, comunio_player_id: 101, name: "Freier Spieler", position: "TW",
        club_name: null, team_id: null, team_name: null, current_value_eur: null, total_points: null },
    ]}/>);

    expect(screen.getAllByRole("columnheader").map((header) => header.textContent))
      .toEqual(["Name", "Position", "Club", "Team", "Punkte", "Marktwert"]);
    expect(screen.getByRole("link", { name: "Testspieler" })).toHaveAttribute("href", "/spieler/7");
    const rows = screen.getAllByRole("row");
    expect(within(rows[1]).getByText("FC Bayern München")).toBeInTheDocument();
    expect(within(rows[1]).getByText("Mein Team")).toBeInTheDocument();
    expect(within(rows[1]).getByText("18")).toBeInTheDocument();
    expect(within(rows[2]).getAllByText("-")).toHaveLength(4);
  });

  it("shows market player details and links to the existing player page", () => {
    render(<TransferTable showOwner={false} items={[{
      player_id: 7, player_name: "Testspieler", position: "ST", club_name: "FC Test",
      team_id: null, team_name: null, total_points: 0, current_value_eur: 1000,
      snapshot_date: "2026-01-01", listed: true, price_eur: 1500, owner_name: "Computer",
    }]}/>);
    expect(screen.getAllByRole("columnheader").map((header) => header.textContent))
      .toEqual(["Name", "Position", "Club", "Team", "Punkte", "Marktwert", "Angebotspreis"]);
    expect(screen.getByRole("link", { name: "Testspieler" })).toHaveAttribute("href", "/spieler/7?from=transfermarkt");
    expect(screen.getByText("FC Test")).toBeInTheDocument();
    expect(screen.getByText("0")).toBeInTheDocument();
    expect(screen.queryByText("Computer")).not.toBeInTheDocument();
  });
});
