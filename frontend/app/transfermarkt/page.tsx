"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { getTransfermarket } from "@/lib/api/transfermarket";
import type { TransferMarketResponse } from "@/lib/api/types";
import { TransferTable } from "@/components/tables/DataTables";
import { EmptyState, ErrorState, Skeleton } from "@/components/shared/States";
import { PageHeader } from "@/components/ui/PageHeader";
import { Pagination } from "@/components/ui/Pagination";
import { dateLabel } from "@/lib/format";

function TransfermarketList() {
  const params = useSearchParams();
  const rawOffset = params.get("offset") ?? "0";
  const parsedOffset = Number(rawOffset);
  const offset = /^\d+$/.test(rawOffset) && Number.isSafeInteger(parsedOffset) ? parsedOffset : 0;
  const [result, setResult] = useState<{ offset: number; data?: TransferMarketResponse; error?: boolean }>();

  useEffect(() => {
    let active = true;
    getTransfermarket({ limit: 25, offset, listed: true })
      .then((data) => { if (active) setResult({ offset, data }); })
      .catch(() => { if (active) setResult({ offset, error: true }); });
    return () => { active = false; };
  }, [offset]);

  const current = result?.offset === offset ? result : undefined;
  if (current?.error) return <ErrorState/>;
  const data = current?.data;
  const showOwner = process.env.NEXT_PUBLIC_SHOW_OWNER_NAME !== "false";
  return <>
    <PageHeader eyebrow="Marktplatz" title="Transfermarkt" description="Aktuelle Angebote aus dem letzten verfügbaren Snapshot."/>
    {data?.snapshot_date && <div className="mb-5 flex items-center justify-between rounded-xl border border-accent/30 bg-accent/10 px-4 py-3 text-sm"><span className="text-secondary">Snapshot</span><strong>{dateLabel(data.snapshot_date)}</strong></div>}
    {!data ? <Skeleton className="h-96"/> : <div className="panel">
      {data.items.length ? <TransferTable items={data.items} showOwner={showOwner}/> : <EmptyState title={data.total > 0 ? "Keine Angebote auf dieser Seite" : data.snapshot_date ? "Keine Spieler auf dem Transfermarkt" : "Noch keine Transfermarktdaten vorhanden"} text={data.total > 0 ? "Gehe zurück, um die vorhandenen Angebote zu sehen." : data.snapshot_date ? "Der letzte Snapshot enthält keine Angebote." : "Die Daten werden beim nächsten erfolgreichen Snapshot erfasst."}/>}
      {(data.items.length > 0 || data.offset > 0) && <Pagination {...data} base="/transfermarkt"/>}
    </div>}
  </>;
}

export default function TransfermarketPage() {
  return <Suspense fallback={<Skeleton className="h-96"/>}><TransfermarketList/></Suspense>;
}
