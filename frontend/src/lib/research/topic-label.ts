export const MAX_RESEARCH_TOPIC_LENGTH = 100_000;
export const MAX_TOPIC_DISPLAY_LABEL_LENGTH = 160;

/**
 * Formats a bounded single-line display label from a research topic without
 * mutating or discarding the full original topic stored on the job.
 */
export function formatTopicLabel(
  topic: string,
  maxChars: number = MAX_TOPIC_DISPLAY_LABEL_LENGTH
): string {
  const normalized = topic.replace(/\s+/g, " ").trim();
  if (!normalized) {
    return "Research Inquiry";
  }
  if (normalized.length <= maxChars) {
    return normalized;
  }
  const cutoff = Math.max(1, maxChars - 3);
  const window = normalized.slice(0, cutoff);
  const lastSpace = window.lastIndexOf(" ");
  const bounded =
    lastSpace >= Math.floor(cutoff / 2) ? window.slice(0, lastSpace) : window;
  const trimmed = bounded.replace(/[\s,;:-]+$/g, "") || normalized.slice(0, cutoff);
  return `${trimmed}...`;
}
