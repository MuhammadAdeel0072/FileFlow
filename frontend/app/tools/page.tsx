import Link from "next/link";
import { implementedTools, type ImplementedTool } from "@/lib/tools";

const groups: { title: string; description: string; match: (tool: ImplementedTool) => boolean }[] = [
  {
    title: "PDF tools",
    description: "Merge, split, rotate, compress and convert PDF files.",
    match: (t) => t.slug.startsWith("pdf-"),
  },
  {
    title: "Document tools",
    description: "Turn Word, PowerPoint and plain-text files into PDFs.",
    match: (t) => ["word-to-pdf", "pptx-to-pdf", "txt-to-pdf"].includes(t.slug),
  },
  {
    title: "Spreadsheet tools",
    description: "Move data between CSV and Excel.",
    match: (t) => ["csv-to-excel", "excel-to-csv"].includes(t.slug),
  },
  {
    title: "Image tools",
    description: "Convert, resize and compress JPG, PNG and WebP images.",
    match: (t) => t.slug.startsWith("image-"),
  },
];

export default function ToolsPage() {
  return (
    <div className="mx-auto max-w-6xl px-4 py-10 sm:px-6">
      <h1 className="text-3xl font-bold text-ink-900">All tools</h1>
      <p className="mt-2 max-w-2xl text-ink-500">
        {implementedTools.length} conversions that work today. Pick a tool to
        open the converter on the homepage with that tool already selected —
        no account needed to try them.
      </p>

      {groups.map((group) => {
        const tools = implementedTools.filter(group.match);
        if (tools.length === 0) return null;
        return (
          <section key={group.title} className="mt-10" aria-labelledby={group.title}>
            <h2 id={group.title} className="text-2xl font-bold text-ink-900">
              {group.title}
            </h2>
            <p className="mt-1 text-ink-500">{group.description}</p>
            <ul className="mt-5 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {tools.map((tool) => (
                <li key={tool.slug}>
                  <Link
                    href={`/?tool=${tool.slug}`}
                    className="block h-full rounded-xl border border-slate-200 bg-white p-5 shadow-sm transition-colors hover:border-brand-500 hover:shadow"
                  >
                    <p className="text-sm font-semibold text-ink-900">{tool.name}</p>
                    <p className="mt-1 text-sm text-ink-500">{tool.description}</p>
                    <p className="mt-3 text-xs font-medium uppercase tracking-wide text-ink-500">
                      {tool.inputFormats.join(" / ").toUpperCase()} →{" "}
                      {tool.outputFormats.join(" / ").toUpperCase()}
                    </p>
                    <p className="mt-3">
                      <span className="inline-block rounded-full bg-emerald-50 px-3 py-1 text-xs font-medium text-emerald-700">
                        Available now
                      </span>
                    </p>
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        );
      })}

      <p className="mt-10 rounded-xl border border-slate-200 bg-white p-5 text-sm text-ink-500 shadow-sm">
        Guest files are deleted after 24 hours; files from signed-in accounts
        are kept for 7 days. Download links expire after 60 minutes. See{" "}
        <Link href="/pricing" className="font-medium text-brand-600 hover:underline">
          Pricing
        </Link>{" "}
        for plan limits.
      </p>
    </div>
  );
}
