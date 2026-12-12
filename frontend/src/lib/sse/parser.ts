/**
 * High-performance, streaming SSE parser.
 * 
 * Handles arbitrary chunk fragmentation, multiple events per chunk,
 * CRLF/LF line endings, heartbeats, event IDs, and payload parsing.
 */

export interface RawSSEEvent {
  id?: string;
  event: string;
  data: string;
}

export class SSEParser {
  private buffer: string = "";

  /**
   * Pushes a new raw text chunk into the parser buffer and returns any
   * complete events parsed so far.
   */
  public push(chunk: string): RawSSEEvent[] {
    this.buffer += chunk;
    const events: RawSSEEvent[] = [];

    // Normalize CRLF to LF for consistent parsing
    this.buffer = this.buffer.replace(/\r\n/g, "\n").replace(/\r/g, "\n");

    // SSE events are delimited by two consecutive newlines ("\n\n")
    let boundaryIndex: number;
    while ((boundaryIndex = this.buffer.indexOf("\n\n")) !== -1) {
      const rawBlock = this.buffer.slice(0, boundaryIndex);
      this.buffer = this.buffer.slice(boundaryIndex + 2);

      const parsedEvent = this.parseEventBlock(rawBlock);
      if (parsedEvent) {
        events.push(parsedEvent);
      }
    }

    return events;
  }

  /**
   * Resets internal buffer state.
   */
  public reset(): void {
    this.buffer = "";
  }

  /**
   * Parses a single double-newline-delimited event block.
   */
  private parseEventBlock(block: string): RawSSEEvent | null {
    const lines = block.split("\n");
    let id: string | undefined;
    let event = "message";
    const dataLines: string[] = [];

    for (const line of lines) {
      // 1. Comments start with ':' (e.g. ": heartbeat")
      if (line.startsWith(":")) {
        // SSE comment/heartbeat, ignored by data parsers
        continue;
      }

      if (line === "") {
        continue;
      }

      // 2. Field name and value extraction
      const colonIdx = line.indexOf(":");
      let field: string;
      let value = "";

      if (colonIdx === -1) {
        field = line;
      } else {
        field = line.slice(0, colonIdx);
        // If value begins with a space, strip that single leading space per SSE spec
        value = line.slice(colonIdx + 1);
        if (value.startsWith(" ")) {
          value = value.slice(1);
        }
      }

      switch (field) {
        case "id":
          id = value;
          break;
        case "event":
          event = value;
          break;
        case "data":
          dataLines.push(value);
          break;
        default:
          // Ignore unsupported fields per SSE specification
          break;
      }
    }

    // If there is no data and no event type other than default, or if it was only comments
    if (dataLines.length === 0 && event === "message" && !id) {
      return null;
    }

    return {
      id,
      event,
      data: dataLines.join("\n"),
    };
  }
}
