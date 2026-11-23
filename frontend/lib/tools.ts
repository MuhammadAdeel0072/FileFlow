/**
 * Implemented tools — Stage 2.
 *
 * These mirror the backend ConversionRegistry EXACTLY (same slugs,
 * same formats). A conversion appears here only after its backend
 * handler is registered AND verified with real files. The UploadCard
 * builds its conversion picker from this list.
 */

export interface ToolOption {
  key: string;
  label: string;
  type: "select" | "text" | "number";
  choices?: string[];
  placeholder?: string;
}

export interface ImplementedTool {
  slug: string;
  name: string;
  description: string;
  inputFormats: string[];
  outputFormats: string[];
  multiFile?: boolean;
  options?: ToolOption[];
}

export const implementedTools: ImplementedTool[] = [
  {
    slug: "pdf-merge",
    name: "Merge PDF",
    description: "Combine several PDFs into one document.",
    inputFormats: [".pdf"],
    outputFormats: [".pdf"],
    multiFile: true,
  },
  {
    slug: "pdf-split",
    name: "Split PDF",
    description: "Split a PDF into smaller PDFs, delivered as a ZIP file.",
    inputFormats: [".pdf"],
    outputFormats: [".zip"],
    options: [
      { key: "pages_per_chunk", label: "Pages per file", type: "number", placeholder: "1" },
    ],
  },
  {
    slug: "pdf-rotate",
    name: "Rotate PDF",
    description: "Rotate every page of a PDF.",
    inputFormats: [".pdf"],
    outputFormats: [".pdf"],
    options: [
      { key: "degrees", label: "Rotation", type: "select", choices: ["90", "180", "270"] },
    ],
  },
  {
    slug: "pdf-compress",
    name: "Compress PDF",
    description: "Shrink a PDF by cleaning up unused objects.",
    inputFormats: [".pdf"],
    outputFormats: [".pdf"],
  },
  {
    slug: "pdf-extract-pages",
    name: "Extract PDF pages",
    description: "Save selected pages of a PDF as a new PDF.",
    inputFormats: [".pdf"],
    outputFormats: [".pdf"],
    options: [
      { key: "pages", label: "Pages (e.g. 2-4)", type: "text", placeholder: "2-4" },
    ],
  },
  {
    slug: "pdf-to-txt",
    name: "PDF to TXT",
    description: "Extract the text of a PDF into a plain-text file.",
    inputFormats: [".pdf"],
    outputFormats: [".txt"],
  },
  {
    slug: "pdf-to-images",
    name: "PDF to images",
    description: "Save every page of a PDF as a JPG or PNG image, delivered as a ZIP file.",
    inputFormats: [".pdf"],
    outputFormats: [".zip"],
    options: [
      { key: "image_format", label: "Image format", type: "select", choices: ["jpg", "png"] },
      { key: "dpi", label: "Resolution (DPI)", type: "number", placeholder: "150" },
    ],
  },
  {
    slug: "pdf-to-excel",
    name: "PDF to Excel",
    description: "Extract tables from a PDF into a spreadsheet.",
    inputFormats: [".pdf"],
    outputFormats: [".xlsx"],
  },
  {
    slug: "pdf-to-word",
    name: "PDF to Word",
    description: "Turn a PDF into an editable Word document.",
    inputFormats: [".pdf"],
    outputFormats: [".docx"],
  },
  {
    slug: "word-to-pdf",
    name: "Word to PDF",
    description: "Turn a Word document into a PDF.",
    inputFormats: [".docx"],
    outputFormats: [".pdf"],
  },
  {
    slug: "pptx-to-pdf",
    name: "PowerPoint to PDF",
    description: "Turn a PowerPoint presentation into a PDF.",
    inputFormats: [".pptx"],
    outputFormats: [".pdf"],
  },
  {
    slug: "txt-to-pdf",
    name: "TXT to PDF",
    description: "Turn a plain-text file into a PDF.",
    inputFormats: [".txt"],
    outputFormats: [".pdf"],
  },
  {
    slug: "image-convert",
    name: "Convert image",
    description: "Convert an image between JPG, PNG and WebP.",
    inputFormats: [".jpg", ".png", ".webp"],
    outputFormats: [".jpg", ".png", ".webp"],
    options: [
      { key: "quality", label: "Quality (1–100)", type: "number", placeholder: "90" },
    ],
  },
  {
    slug: "image-resize",
    name: "Resize image",
    description: "Resize an image to a width and/or height in pixels.",
    inputFormats: [".jpg", ".png", ".webp"],
    outputFormats: [".jpg", ".png", ".webp"],
    options: [
      { key: "width", label: "Width (px)", type: "number", placeholder: "800" },
      { key: "height", label: "Height (px)", type: "number", placeholder: "600" },
    ],
  },
  {
    slug: "image-compress",
    name: "Compress image",
    description: "Shrink an image file by re-encoding it at lower quality.",
    inputFormats: [".jpg", ".png", ".webp"],
    outputFormats: [".jpg", ".png", ".webp"],
    options: [
      { key: "quality", label: "Quality (1–100)", type: "number", placeholder: "70" },
    ],
  },
  {
    slug: "csv-to-excel",
    name: "CSV to Excel",
    description: "Turn a CSV file into an Excel workbook.",
    inputFormats: [".csv"],
    outputFormats: [".xlsx"],
  },
  {
    slug: "excel-to-csv",
    name: "Excel to CSV",
    description: "Turn an Excel workbook (first sheet) into a CSV file.",
    inputFormats: [".xlsx"],
    outputFormats: [".csv"],
  },
];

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
    implemented: true,
  },
  {
    slug: "word-to-pdf",
    name: "Word to PDF",
    description: "Convert a Word document into a shareable PDF.",
    inputFormat: "DOCX",
    outputFormat: "PDF",
    implemented: true,
  },
  {
    slug: "pptx-to-pdf",
    name: "PowerPoint to PDF",
    description: "Turn a PowerPoint presentation into a PDF.",
    inputFormat: "PPTX",
    outputFormat: "PDF",
    implemented: true,
  },
  {
    slug: "pdf-to-excel",
    name: "PDF to Excel",
    description: "Extract tables from a PDF into a spreadsheet.",
    inputFormat: "PDF",
    outputFormat: "XLSX",
    implemented: true,
  },
  {
    slug: "pdf-to-images",
    name: "PDF to Images",
    description: "Save PDF pages as JPG or PNG images.",
    inputFormat: "PDF",
    outputFormat: "JPG / PNG",
    implemented: true,
  },
  {
    slug: "merge-pdf",
    name: "Merge PDF",
    description: "Combine several PDFs into one document.",
    inputFormat: "PDF",
    outputFormat: "PDF",
    implemented: true,
  },
  {
    slug: "compress-pdf",
    name: "Compress PDF",
    description: "Shrink a PDF file to a smaller size.",
    inputFormat: "PDF",
    outputFormat: "PDF",
    implemented: true,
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
