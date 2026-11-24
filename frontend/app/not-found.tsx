import Link from "next/link";

export default function NotFound() {
  return (
    <div className="mx-auto max-w-6xl px-4 py-20 text-center sm:px-6">
      <div className="mx-auto max-w-md rounded-xl border border-slate-200 bg-white p-8 shadow-sm">
        <span
          className="mx-auto flex h-12 w-12 items-center justify-center rounded-lg bg-brand-600 text-xl font-bold text-white"
          aria-hidden="true"
        >
          F
        </span>
        <h1 className="mt-4 text-3xl font-bold text-ink-900">Page not found</h1>
        <p className="mt-2 text-sm text-ink-500">
          The page you are looking for doesn&apos;t exist, or it may have
          moved. Check the address, or head back to FileFlow to convert a file.
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          <Link
            href="/"
            className="rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700"
          >
            Go home
          </Link>
          <Link
            href="/tools"
            className="rounded-lg bg-white px-5 py-3 text-sm font-medium text-ink-900 ring-1 ring-slate-300 hover:bg-slate-100"
          >
            Browse all tools
          </Link>
        </div>
      </div>
    </div>
  );
}
