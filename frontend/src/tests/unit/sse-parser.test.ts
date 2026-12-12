import { describe, it, expect } from "vitest";
import { SSEParser } from "@/lib/sse/parser";

describe("SSEParser Unit Tests", () => {
  it("parses a standard SSE event with id, event, and JSON data", () => {
    const parser = new SSEParser();
    const chunk = "id: 1731163200-0\nevent: research.stage.progress\ndata: {\"stage\":\"query_generation\",\"step\":1}\n\n";
    const events = parser.push(chunk);

    expect(events.length).toBe(1);
    expect(events[0].id).toBe("1731163200-0");
    expect(events[0].event).toBe("research.stage.progress");
    expect(events[0].data).toBe('{"stage":"query_generation","step":1}');
  });

  it("handles CRLF (\\r\\n) line endings identically to LF", () => {
    const parser = new SSEParser();
    const chunk = "id: 100-1\r\nevent: job.started\r\ndata: {\"engine\":\"storm\"}\r\n\r\n";
    const events = parser.push(chunk);

    expect(events.length).toBe(1);
    expect(events[0].id).toBe("100-1");
    expect(events[0].event).toBe("job.started");
    expect(events[0].data).toBe('{"engine":"storm"}');
  });

  it("handles fragmented network chunks across buffer boundaries", () => {
    const parser = new SSEParser();

    // Chunk 1: partial field
    const res1 = parser.push("id: stream-1\nevent: rese");
    expect(res1.length).toBe(0);

    // Chunk 2: rest of event line, partial data
    const res2 = parser.push("arch.source.discovered\ndata: {\"url\":\"https://");
    expect(res2.length).toBe(0);

    // Chunk 3: rest of data and closing double newline
    const res3 = parser.push("arxiv.org/abs/2301.0001\"}\n\n");
    expect(res3.length).toBe(1);
    expect(res3[0].id).toBe("stream-1");
    expect(res3[0].event).toBe("research.source.discovered");
    expect(res3[0].data).toBe('{"url":"https://arxiv.org/abs/2301.0001"}');
  });

  it("parses multiple distinct events delivered within a single chunk", () => {
    const parser = new SSEParser();
    const chunk =
      "id: 1-0\nevent: job.queued\ndata: {}\n\n" +
      "id: 2-0\nevent: job.started\ndata: {\"worker\":\"w-1\"}\n\n";

    const events = parser.push(chunk);
    expect(events.length).toBe(2);
    expect(events[0].event).toBe("job.queued");
    expect(events[1].event).toBe("job.started");
  });

  it("ignores heartbeat comments and empty event blocks", () => {
    const parser = new SSEParser();
    const chunk =
      ": heartbeat\n\n" +
      ": ping\n\n" +
      "id: 3-0\nevent: research.stage.progress\ndata: {\"step\":2}\n\n";

    const events = parser.push(chunk);
    expect(events.length).toBe(1);
    expect(events[0].id).toBe("3-0");
    expect(events[0].event).toBe("research.stage.progress");
  });

  it("concatenates multi-line data fields with newline per SSE specification", () => {
    const parser = new SSEParser();
    const chunk = "id: 4-0\nevent: article.chunk\ndata: Line 1\ndata: Line 2\n\n";

    const events = parser.push(chunk);
    expect(events.length).toBe(1);
    expect(events[0].data).toBe("Line 1\nLine 2");
  });
});
