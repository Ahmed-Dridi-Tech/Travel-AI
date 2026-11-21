import { Fragment, type ReactNode } from "react";

/** **bold** segments of one line, as React nodes (no HTML injection: everything stays plain text). */
function inline(line: string): ReactNode[] {
  return line.split(/(\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4 ? (
      <strong key={i} className="font-semibold">
        {part.slice(2, -2)}
      </strong>
    ) : (
      <Fragment key={i}>{part}</Fragment>
    ),
  );
}

/** The small subset of Markdown the assistant uses: paragraphs, "- " bullet lists and **bold**. */
export function RichText({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let bullets: string[] = [];
  const flush = () => {
    if (bullets.length) {
      blocks.push(
        <ul key={`ul${blocks.length}`} className="my-1.5 list-disc space-y-0.5 ps-5">
          {bullets.map((b, i) => (
            <li key={i}>{inline(b)}</li>
          ))}
        </ul>,
      );
      bullets = [];
    }
  };
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const bullet = line.match(/^[-•*]\s+(.*)$/);
    if (bullet) {
      bullets.push(bullet[1]);
      continue;
    }
    flush();
    if (line) {
      blocks.push(
        <p key={`p${blocks.length}`} className="[&:not(:first-child)]:mt-2">
          {inline(line)}
        </p>,
      );
    }
  }
  flush();
  return <>{blocks}</>;
}
