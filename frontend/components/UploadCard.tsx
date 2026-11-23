"use client";

import { useRef, useState } from "react";
import { UploadCloud } from "lucide-react";

/**
 * UploadCard — Stage 1 SHELL ONLY.
 *
 * This is a presentational component: it shows the drop zone, the file
 * picker and the supported-format / size information, but it performs NO
 * upload and NO conversion. The "Select Files" button is intentionally
 * disabled and labelled as coming in Stage 2, so the UI never pretends a
 * conversion works. There is no fake progress and no mock result.
 *
 * Stage 2 wires this card to POST /api/uploads and the job-status API.
 */
export default function UploadCard() {
  const [isDragging, setIsDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  return (
    <div
      role="region"
      aria-label="File upload (coming soon)"
      onDragOver={(e) => {
        e.preventDefault();
        setIsDragging(true);
      }}
      onDragLeave={() => setIsDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setIsDragging(false);
        // Stage 2: accept dropped files here.
      }}
      className={`mx-auto mt-10 max-w-2xl rounded-2xl border-2 border-dashed bg-slate-50 p-8 text-center transition-colors sm:p-10 ${
        isDragging ? "border-brand-600 bg-brand-50" : "border-slate-300"
      }`}
    >
      <UploadCloud className="mx-auto h-10 w-10 text-brand-600" aria-hidden="true" />
      <p className="mt-4 text-lg font-semibold text-ink-900">
        Drag and drop your file here
      </p>
      <p className="mt-1 text-sm text-ink-500">
        PDF, Word, Excel, PowerPoint and image files · Free plan: up to 25 MB
        per file · No sign-up needed to try a free conversion
      </p>

      <input
        ref={inputRef}
        type="file"
        className="hidden"
        aria-hidden="true"
        tabIndex={-1}
        disabled
      />
      <button
        type="button"
        disabled
        aria-disabled="true"
        title="Uploads open with Stage 2 — conversion is not available yet"
        className="mt-6 cursor-not-allowed rounded-lg bg-slate-300 px-5 py-3 text-sm font-medium text-white"
      >
        Select Files — coming in Stage 2
      </button>

      <p className="mt-4 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
        Stage 1 shell: this upload area is a preview only. File conversion is
        not available yet — it arrives with Stage 2.
      </p>
    </div>
  );
}
