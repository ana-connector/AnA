import icons from "@/lib/material-icons.json";
import { cn } from "@/lib/utils";

const fileNames: Record<string, string> = icons.fileNames;
const fileExtensions: Record<string, string> = icons.fileExtensions;
const folderNames: Record<string, string> = icons.folderNames;
const folderNamesExpanded: Record<string, string> = icons.folderNamesExpanded;

function Icon({ file, className }: { file: string; className?: string }) {
  // The theme's SVGs are local static assets, not user-supplied URLs.
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={`/material-icons/${file}`} alt="" aria-hidden="true" className={cn("size-4 shrink-0", className)} />;
}

/** Material Icon Theme matches full filenames before compound extensions. */
export function FileTypeIcon({ name, className }: { name: string; className?: string }) {
  const lower = name.toLowerCase();
  const parts = lower.split(".");
  let file = fileNames[lower];
  for (let i = 1; !file && i < parts.length; i++) {
    file = fileExtensions[parts.slice(i).join(".")];
  }
  return <Icon file={file ?? icons.file} className={className} />;
}

export function FolderTypeIcon({ name, open }: { name: string; open: boolean }) {
  const names = open ? folderNamesExpanded : folderNames;
  return <Icon file={names[name.toLowerCase()] ?? (open ? icons.folderExpanded : icons.folder)} />;
}
