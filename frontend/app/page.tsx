import Link from "next/link";
import UploadCard from "@/components/UploadCard";
import { popularTools } from "@/lib/tools";

export default function HomePage() {
  return (
    <div>
      {/* Hero */}
      <section className="mx-auto max-w-6xl px-4 pb-10 pt-14 text-center sm:px-6 sm:pt-20">
        <h1 className="mx-auto max-w-3xl text-4xl font-bold leading-tight tracking-tight text-ink-900 sm:text-5xl">
          All Your Files. One Simple Conversion Platform.
        </h1>
        <p className="mx-auto mt-4 max-w-2xl text-lg text-ink-500">
          Convert PDFs, documents, spreadsheets, presentations, and images in
          seconds. Simple, secure, and effortless.
        </p>
        <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
          <Link
            href="/tools"
            className="rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700"
          >
            Explore All Tools
          </Link>
          <Link
            href="/pricing"
            className="rounded-lg border border-slate-300 px-5 py-3 text-sm font-medium text-ink-900 hover:bg-slate-50"
          >
            View Pricing
          </Link>
        </div>

        <UploadCard />
      </section>

      {/* Popular tools */}
      <section className="mx-auto max-w-6xl px-4 pb-16 sm:px-6" aria-labelledby="popular-tools">
        <h2 id="popular-tools" className="text-2xl font-bold text-ink-900">
          Popular tools
        </h2>
        <p className="mt-1 text-ink-500">
          The conversions people use most — the ones marked available work
          today; more tools are on the way.
        </p>
        <ul className="mt-6 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {popularTools.map((tool) => {
            const card = (
              <>
                <p className="text-sm font-semibold text-ink-900">{tool.name}</p>
                <p className="mt-1 text-sm text-ink-500">{tool.description}</p>
                <p className="mt-3 text-xs font-medium uppercase tracking-wide text-ink-500">
                  {tool.inputFormat} → {tool.outputFormat}
                </p>
                <p className="mt-3">
                  {tool.implemented ? (
                    <span className="inline-block rounded-full bg-emerald-50 px-3 py-1 text-xs font-medium text-emerald-700">
                      Available now
                    </span>
                  ) : (
                    <span className="inline-block rounded-full bg-brand-50 px-3 py-1 text-xs font-medium text-brand-700">
                      Coming soon
                    </span>
                  )}
                </p>
              </>
            );
            // Available tools link to the homepage converter with that
            // tool preselected; coming-soon tools stay inert cards.
            return tool.implemented ? (
              <li key={tool.slug}>
                <Link
                  href={`/?tool=${tool.slug}`}
                  className="block rounded-xl border border-slate-200 bg-white p-5 shadow-sm transition-colors hover:border-brand-500 hover:shadow"
                >
                  {card}
                </Link>
              </li>
            ) : (
              <li
                key={tool.slug}
                className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
              >
                {card}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
