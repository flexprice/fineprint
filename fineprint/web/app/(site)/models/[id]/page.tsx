import Link from "next/link";
import { notFound } from "next/navigation";
import type { Metadata } from "next";
import { marketData, marketDataUpdatedDate, type ExternalModel } from "@/lib/market-data";
import { ProviderIcon } from "@/components/provider-icon";

export function generateStaticParams() {
  return marketData.rows.map((model) => ({ id: model.id }));
}

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const { id } = await params;
  const model = marketData.rows.find((row) => row.id === decodeURIComponent(id));
  if (!model) return {};
  return { title: `${model.label} · Flexprice Model Intelligence`, description: `${model.label} capability, preference, adoption, platform scores, and Flexprice Index.` };
}

function formatReleaseDate(value: string) {
  return new Date(`${value}T00:00:00Z`).toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

function compactTokens(value: number) {
  if (value >= 1_000_000_000_000) return `${(value / 1_000_000_000_000).toFixed(1)}T`;
  if (value >= 1_000_000_000) return `${(value / 1_000_000_000).toFixed(1)}B`;
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return String(Math.round(value));
}

function platformEvidence(model: ExternalModel) {
  const aa = model.sources.artificial_analysis;
  const arena = model.sources.arena;
  const openrouter = model.sources.openrouter;
  const tasks = model.sources.flexprice_tasks;
  return [
    {
      platform: "Artificial Analysis",
      published: aa ? `${aa.raw.toFixed(1)} Intelligence Index` : "Not published in this refresh",
      input: aa ? `${aa.normalized.toFixed(1)} capability` : "No normalized input",
      present: Boolean(aa),
    },
    {
      platform: "Arena",
      published: arena ? `${arena.raw.toFixed(1)} rating${arena.votes ? ` · ${arena.votes.toLocaleString("en-US")} votes` : ""}` : "Not published in this refresh",
      input: arena ? `${arena.normalized.toFixed(1)} preference` : "No normalized input",
      present: Boolean(arena),
    },
    {
      platform: "OpenRouter",
      published: openrouter ? `${compactTokens(openrouter.raw)} monthly tokens` : "No public monthly usage",
      input: openrouter ? `${openrouter.normalized.toFixed(1)} adoption` : "No normalized input",
      present: Boolean(openrouter),
    },
    {
      platform: "Flexprice tasks",
      published: tasks ? `${tasks.raw.toFixed(1)} local task composite` : "No local task result",
      input: tasks ? `${tasks.normalized.toFixed(1)} task input` : "No normalized input",
      present: Boolean(tasks),
    },
  ];
}

export default async function ModelPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const model = marketData.rows.find((row) => row.id === decodeURIComponent(id));
  if (!model) notFound();
  const evidence = platformEvidence(model);
  return <div className="shell py-12">
    <Link href="/#leaderboard" className="font-mono text-[12px] text-faint hover:text-muted">Back to rankings</Link>
    <div className="mt-4 flex flex-wrap items-center gap-3">
      <ProviderIcon brand={model.creator} size={30} />
      <h1 className="display text-[clamp(2rem,5vw,2.8rem)]">{model.label}</h1>
      {model.is_recent && <span className="rounded-full border border-accent/30 bg-accent/10 px-2 py-1 text-[10px] font-semibold uppercase tracking-[.08em] text-accent">New</span>}
    </div>
    <p className="mt-3 text-muted">
      Flexprice model metrics · updated {marketDataUpdatedDate}
      {model.release_date && <> · released {formatReleaseDate(model.release_date)}</>}
    </p>
    {model.modelsdev && <p className="mt-1 text-[12px] text-faint">models.dev canonical model {model.modelsdev.id} · {model.modelsdev.provider_entries ?? 0} provider listings</p>}
    <div className="mt-8 grid sm:grid-cols-2 lg:grid-cols-4 gap-3">{[
      ["Capability", "capability", model.metrics?.capability], ["Preference", "preference", model.metrics?.preference],
      ["Adoption", "adoption", model.metrics?.adoption], ["Flexprice Index", "overall", model.overall],
    ].map(([label, key, value]) => {
      const description = key === "overall" ? (model.sources.flexprice_tasks ? "Public signals + local Flexprice task results" : "Public signals only") : key === "capability" ? "Benchmark and model features" : key === "preference" ? "Developer selection and Arena" : "Monthly model usage";
      return <section key={String(label)} className="card rounded-xl p-5"><p className="font-mono text-[11px] uppercase tracking-[.1em] text-faint">{label}</p><p className="mt-2 text-3xl font-semibold">{value == null ? "N/A" : Number(value).toFixed(1)}</p><p className="mt-1 text-[12px] text-muted">{description}</p></section>;
    })}</div>

    <section className="mt-8 card rounded-xl overflow-hidden">
      <div className="border-b border-line px-5 py-4">
        <h2 className="display text-[1.35rem]">Platform scores</h2>
        <p className="mt-1 text-[12px] text-muted">Published evidence from each platform, alongside the normalized value FinePrint uses in the composite metrics.</p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-[12.5px]">
          <thead><tr className="border-b border-line text-left text-[11px] uppercase tracking-wide text-muted">
            <th className="px-5 py-3">Platform</th>
            <th className="px-3 py-3">Published result</th>
            <th className="px-5 py-3 text-right">FinePrint input</th>
          </tr></thead>
          <tbody>{evidence.map((row) => <tr key={row.platform} className="border-b border-line/70 last:border-b-0">
            <td className="px-5 py-3 font-medium">{row.platform}</td>
            <td className={`px-3 py-3 ${row.present ? "" : "text-faint"}`}>{row.published}</td>
            <td className={`px-5 py-3 text-right tabular-nums ${row.present ? "" : "text-faint"}`}>{row.input}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </section>

    <p className="mt-8 text-[12px] text-muted">{marketData.methodology.index_description} The Index is a composite, not a standalone contract-extraction accuracy score. Arena values come from the official public Arena leaderboard dataset when available. Read the <Link href="/methodology" className="text-accent hover:underline">methodology</Link>.</p>
  </div>;
}
