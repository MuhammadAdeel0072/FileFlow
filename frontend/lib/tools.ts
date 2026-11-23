/**
 * Tool catalogue — Stage 1.
 *
 * `implemented: false` on every entry is deliberate and honest: no converter
 * exists yet. Stage 2 flips entries to `implemented: true` only when the
 * matching conversion is registered in the backend registry AND verified
 * end-to-end. The frontend must never advertise a conversion the backend
 * cannot perform.
 */

export interface Tool {
  slug: string;
  name: string;
  description: string;
  inputFormat: string;
  outputFormat: string;
  implemented: boolean;
}

export const popularTools: Tool[] = [
  {
    slug: "pdf-to-word",
    name: "PDF to Word",
    description: "Turn a PDF into an editable Word document.",
    inputFormat: "PDF",
    outputFormat: "DOCX",
    implemented: false,
  },
  {
    slug: "word-to-pdf",
    name: "Word to PDF",
    description: "Convert a Word document into a shareable PDF.",
    inputFormat: "DOCX",
    outputFormat: "PDF",
    implemented: false,
  },
  {
    slug: "pdf-to-excel",
    name: "PDF to Excel",
    description: "Extract tables from a PDF into a spreadsheet.",
    inputFormat: "PDF",
    outputFormat: "XLSX",
    implemented: false,
  },
  {
    slug: "pdf-to-jpg",
    name: "PDF to JPG",
    description: "Save PDF pages as JPG images.",
    inputFormat: "PDF",
    outputFormat: "JPG",
    implemented: false,
  },
  {
    slug: "merge-pdf",
    name: "Merge PDF",
    description: "Combine several PDFs into one document.",
    inputFormat: "PDF",
    outputFormat: "PDF",
    implemented: false,
  },
  {
    slug: "compress-pdf",
    name: "Compress PDF",
    description: "Shrink a PDF file to a smaller size.",
    inputFormat: "PDF",
    outputFormat: "PDF",
    implemented: false,
  },
  {
    slug: "jpg-to-pdf",
    name: "JPG to PDF",
    description: "Turn JPG images into a PDF document.",
    inputFormat: "JPG",
    outputFormat: "PDF",
    implemented: false,
  },
  {
    slug: "image-to-pdf",
    name: "Image to PDF",
    description: "Convert an image into a PDF file.",
    inputFormat: "PNG / JPG",
    outputFormat: "PDF",
    implemented: false,
  },
];
