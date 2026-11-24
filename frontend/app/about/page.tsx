import Link from "next/link";
import { implementedTools } from "@/lib/tools";

export default function AboutPage() {
  return (
    <div className="mx-auto max-w-6xl px-4 py-10 sm:px-6">
      <h1 className="text-3xl font-bold text-ink-900">About FileFlow</h1>
      <p className="mt-2 max-w-2xl text-lg text-ink-500">
        FileFlow is a simple, secure file conversion platform. Convert PDFs,
        documents, spreadsheets, presentations and images in seconds — no
        software to install, no account needed to try it.
      </p>

      <section
        className="mt-8 rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        aria-labelledby="what-heading"
      >
        <h2 id="what-heading" className="text-xl font-bold text-ink-900">
          What FileFlow does
        </h2>
        <p className="mt-3 text-sm text-ink-700">
          Pick a conversion, drop in your file, and download the result.
          Conversions run on the FileFlow server, so nothing is installed on
          your device and your files never pass through a third-party
          converter. Guests can convert right away; signing up for a free
          account adds a 30-day conversion history and a 7-day file
          retention window.
        </p>
        <p className="mt-3 text-sm text-ink-700">
          FileFlow currently offers {implementedTools.length} conversions,
          including merging, splitting, rotating and compressing PDFs, turning
          PDFs into Word documents, spreadsheets, text and images, converting
          Word and PowerPoint files to PDF, moving data between CSV and Excel,
          and converting, resizing and compressing images. See the full list
          on the{" "}
          <Link href="/tools" className="font-medium text-brand-600 hover:underline">
            All Tools page
          </Link>
          .
        </p>
      </section>

      <section
        className="mt-6 rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        aria-labelledby="privacy-heading"
      >
        <h2 id="privacy-heading" className="text-xl font-bold text-ink-900">
          Privacy &amp; retention
        </h2>
        <ul className="mt-3 list-disc space-y-2 pl-5 text-sm text-ink-700">
          <li>
            <span className="font-medium text-ink-900">Guest files</span> are
            deleted after 24 hours.
          </li>
          <li>
            <span className="font-medium text-ink-900">Logged-in users&apos; files</span>{" "}
            are deleted after 7 days.
          </li>
          <li>
            <span className="font-medium text-ink-900">Download links</span>{" "}
            expire after 60 minutes, and a download link only works for the
            person who created the conversion.
          </li>
          <li>
            Files are used only to perform the conversion you asked for. They
            are not shared with anyone else.
          </li>
          <li>
            Deleting your account removes your profile and your files are
            deleted under the normal retention rules.
          </li>
        </ul>
      </section>

      <section
        className="mt-6 rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        aria-labelledby="plans-heading"
      >
        <h2 id="plans-heading" className="text-xl font-bold text-ink-900">
          Plans
        </h2>
        <p className="mt-3 text-sm text-ink-700">
          The Free plan includes 10 conversions a month, files up to 25 MB
          and 30 days of history. Pro — up to 100 MB per file, a priority
          queue, 365 days of history and unlimited conversions subject to
          fair use — is not available to buy yet. See{" "}
          <Link href="/pricing" className="font-medium text-brand-600 hover:underline">
            Pricing
          </Link>{" "}
          for the full comparison.
        </p>
        <p className="mt-4">
          <Link
            href="/"
            className="inline-block rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700"
          >
            Convert a file
          </Link>
        </p>
      </section>
    </div>
  );
}
