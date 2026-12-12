import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ResearchComposer } from "@/components/research/ResearchComposer";
import { projectsApi } from "@/lib/api/projects";
import { documentsApi } from "@/lib/api/documents";
import { researchApi } from "@/lib/api/research";
import { workspacesApi } from "@/lib/api/workspaces";
import { authApi } from "@/lib/api/auth";
import { useAuthStore } from "@/lib/auth-store";
import { accountKeys, workspaceKeys } from "@/lib/query-client";

const mockProjects = [
  {
    id: "proj-101",
    workspace_id: "ws-1",
    name: "AI Safety Lab",
    description: "Evaluations",
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
  },
];

describe("ResearchComposer Unit Tests", () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    vi.restoreAllMocks();
    useAuthStore.getState().setSession("test-token", 900, { id: "research-test-user", email: "research@example.test", full_name: "Research Test", is_active: true, is_verified: true, created_at: new Date().toISOString() });
    vi.spyOn(authApi, "getPreferences").mockResolvedValue({ theme_preference: "system", max_search_results: 13, max_perspective_count: 5, is_persisted: true, created_at: null, updated_at: null });
    vi.spyOn(projectsApi, "listProjects").mockResolvedValue(mockProjects);
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue({ items: [], total: 0, skip: 0, limit: 100 });
    vi.spyOn(workspacesApi, "listMembers").mockResolvedValue([
      { id: "mem-1", workspace_id: "ws-1", user_id: "research-test-user", role: "researcher", created_at: new Date().toISOString() },
    ]);
  });

  const renderComponent = (onSuccess = vi.fn()) => {
    return render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer
          workspaceId="ws-1"
          defaultProjectId="proj-101"
          onSuccess={onSuccess}
        />
      </QueryClientProvider>
    );
  };

  it("defaults to Combined and submits Internet mode without requiring documents", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-internet", project_id: "proj-101", workspace_id: "ws-1", topic: "Public sources",
      engine_type: "native", status: "queued", idempotency_key: "internet-key", created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(), polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
    });
    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");
    expect(screen.getByRole("radio", { name: "Combined" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText(/Private document-derived content is excluded from external web-search queries/i)).toBeDefined();
    fireEvent.click(screen.getByRole("radio", { name: "Internet" }));
    expect(screen.getByRole("radio", { name: "Internet" })).toHaveAttribute("aria-checked", "true");
    fireEvent.change(screen.getByPlaceholderText(/Describe the question, context, scope/i), { target: { value: "Public sources" } });
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1));
    expect(submitSpy.mock.calls[0][1]).toMatchObject({ source_mode: "internet", project_id: "proj-101" });
  });

  it("requires a known eligible document in Knowledge Base-only mode", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob");
    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");
    fireEvent.click(screen.getByRole("radio", { name: "Knowledge Base" }));
    expect(await screen.findByText(/No eligible indexed Knowledge Base documents/i)).toBeDefined();
    expect(screen.getByRole("button", { name: /Start Research/i })).toBeDisabled();
    fireEvent.submit(container.querySelector("form")!);
    expect(submitSpy).not.toHaveBeenCalled();
  });

  it("allows Combined mode with an empty document set and submits the canonical mode", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-combined", project_id: "proj-101", workspace_id: "ws-1", topic: "Combined without local docs",
      engine_type: "native", status: "queued", idempotency_key: "combined-key", created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(), polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
    });
    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");
    fireEvent.change(screen.getByPlaceholderText(/Describe the question, context, scope/i), { target: { value: "Combined without local docs" } });
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1));
    expect(submitSpy.mock.calls[0][1]).toMatchObject({ source_mode: "hybrid" });
  });

  it("supports arrow-key selection with radio semantics", async () => {
    renderComponent();
    await screen.findByText("AI Safety Lab");
    const combined = screen.getByRole("radio", { name: "Combined" });
    fireEvent.keyDown(combined, { key: "ArrowLeft" });
    expect(screen.getByRole("radio", { name: "Internet" })).toHaveAttribute("aria-checked", "true");
  });

  it("allows Knowledge Base-only submission when an indexed project document is available", async () => {
    vi.spyOn(documentsApi, "listDocuments").mockResolvedValue({
      items: [{
        id: "doc-indexed", project_id: "proj-101", workspace_id: "ws-1", title: "Indexed source",
        original_filename: "source.pdf", file_type: "pdf", parsing_status: "completed",
        created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      }], total: 1, skip: 0, limit: 100,
    });
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-kb", project_id: "proj-101", workspace_id: "ws-1", topic: "Local only",
      engine_type: "native", status: "queued", idempotency_key: "kb-key", created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(), polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
    });
    const { container } = renderComponent();
    await screen.findByText("Indexed source");
    fireEvent.click(screen.getByRole("radio", { name: "Knowledge Base" }));
    fireEvent.change(screen.getByPlaceholderText(/Describe the question, context, scope/i), { target: { value: "Local only" } });
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1));
    expect(submitSpy.mock.calls[0][1]).toMatchObject({ source_mode: "knowledge_base" });
  });

  it("recovers a valid Edit Research source mode and uses Combined for historical null mode", async () => {
    const sourceId = "11111111-1111-4111-8111-111111111117";
    vi.spyOn(researchApi, "getJob").mockResolvedValue({
      id: sourceId, project_id: "proj-101", workspace_id: "ws-1", topic: "Recovered source mode", engine_type: "native",
      status: "completed", idempotency_key: "original-source", created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
      execution_parameters: { max_search_results: 13, max_perspective_count: 5, source_mode: "internet" },
    });
    const view = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={sourceId} />
      </QueryClientProvider>
    );
    await screen.findByText("Create a new research from an existing one");
    expect(screen.getByRole("radio", { name: "Internet" })).toHaveAttribute("aria-checked", "true");
    view.unmount();

    queryClient.clear();
    vi.spyOn(researchApi, "getJob").mockResolvedValueOnce({
      id: sourceId, project_id: "proj-101", workspace_id: "ws-1", topic: "Historical source mode", engine_type: "native",
      status: "completed", idempotency_key: "original-historical", created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
      execution_parameters: { max_search_results: 13, max_perspective_count: 5, source_mode: null },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={sourceId} />
      </QueryClientProvider>
    );
    await screen.findByText(/No explicit source mode is available for this older request/i);
    expect(screen.getByRole("radio", { name: "Combined" })).toHaveAttribute("aria-checked", "true");
  });

  it("renders the topic and project controls with Native-only engine information", async () => {
    renderComponent();

    expect(await screen.findByLabelText(/Research project/i)).toBeDefined();
    expect(screen.getByPlaceholderText(/Describe the question, context, scope/i)).toBeDefined();
    expect(screen.getByText("AXIOM Native")).toBeDefined();
    expect(screen.queryByText(/legacy STORM|legacy Co-STORM/i)).toBeNull();
    expect(screen.queryByLabelText(/idempotency/i)).toBeNull();
  });

  it("enforces 100,000 character limit validation on the topic field", async () => {
    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");

    expect(screen.getByText(`${(0).toLocaleString()} / ${(100_000).toLocaleString()}`)).toBeDefined();

    const textarea = screen.getByPlaceholderText(/Describe the question, context, scope/i);
    fireEvent.change(textarea, { target: { value: "a".repeat(100_001) } });
    expect(screen.getByText(`${(100_001).toLocaleString()} / ${(100_000).toLocaleString()}`)).toBeDefined();

    const form = container.querySelector("form")!;
    fireEvent.submit(form);

    expect(
      await screen.findByText(/Research topic must not exceed 100,000 characters/i)
    ).toBeDefined();
  });

  it("accepts and submits a 100,000-character multiline research topic", async () => {
    const multiline100k = `Research Brief\n\n${"x".repeat(99_984)}`;
    expect(multiline100k.length).toBe(100_000);

    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-100k",
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: multiline100k,
      engine_type: "native",
      status: "queued",
      idempotency_key: "test-idempotency-100k",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });

    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");

    const textarea = screen.getByPlaceholderText(/Describe the question, context, scope/i);
    fireEvent.change(textarea, { target: { value: multiline100k } });
    expect(screen.getByText(`${(100_000).toLocaleString()} / ${(100_000).toLocaleString()}`)).toBeDefined();

    const form = container.querySelector("form")!;
    fireEvent.submit(form);

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledTimes(1);
    });
    expect(submitSpy).toHaveBeenCalledWith(
      "ws-1",
      expect.objectContaining({
        topic: multiline100k,
      })
    );
  });

  it("submits research job with generated idempotency key and notifies onSuccess", async () => {
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-abc",
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: "RLHF Scaling Laws",
      engine_type: "storm",
      status: "queued",
      idempotency_key: "test-idempotency-key",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });

    const onSuccess = vi.fn();
    const { container } = renderComponent(onSuccess);
    await screen.findByText("AI Safety Lab");

    const textarea = screen.getByPlaceholderText(/Describe the question, context, scope/i);
    fireEvent.change(textarea, { target: { value: "RLHF Scaling Laws" } });

    const form = container.querySelector("form")!;
    fireEvent.submit(form);

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledTimes(1);
    });

    expect(submitSpy).toHaveBeenCalledWith(
      "ws-1",
      expect.objectContaining({
        project_id: "proj-101",
        topic: "RLHF Scaling Laws",
        engine_type: "native",
      })
    );

    // Verify submission generated an idempotency key
    const callArgs = submitSpy.mock.calls[0][1];
    expect(callArgs.idempotency_key).toBeDefined();
    expect(typeof callArgs.idempotency_key).toBe("string");
    expect(callArgs.parameters).toEqual({ max_search_results: 13, max_perspective_count: 5 });

    expect(onSuccess).toHaveBeenCalled();
  });

  it("initializes account defaults while preserving manual per-inquiry overrides across preference refreshes", async () => {
    vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-preferences", project_id: "proj-101", workspace_id: "ws-1", topic: "Preference test",
      engine_type: "native", status: "queued", idempotency_key: "idem-preferences", created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(), polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
    });
    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    const search = await screen.findByLabelText(/Evidence retrieval budget \(13\)/i);
    const perspectives = screen.getByLabelText(/Requested research perspectives \(5\)/i);
    fireEvent.change(search, { target: { value: "18" } });
    queryClient.setQueryData(accountKeys.preferences("research-test-user"), {
      theme_preference: "dark", max_search_results: 20, max_perspective_count: 6, is_persisted: true, created_at: null, updated_at: null,
    });
    await waitFor(() => expect(search).toHaveValue("18"));
    await waitFor(() => expect(perspectives).toHaveValue("6"));
    fireEvent.change(screen.getByPlaceholderText(/Describe the question, context, scope/i), { target: { value: "Preference test" } });
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(researchApi.submitJob).toHaveBeenCalledWith("ws-1", expect.objectContaining({
      parameters: { max_search_results: 18, max_perspective_count: 6 },
    })));
  });

  it.each([
    [true, 4],
    ["18", 4],
    [12.5, 4],
    [31, 4],
    [10, false],
    [10, "4"],
    [10, 1.5],
    [10, 9],
    [undefined, undefined],
    [Number.NaN, Number.POSITIVE_INFINITY],
  ])("rejects malformed cached preference values and submits canonical defaults (%s, %s)", async (searchValue, perspectiveValue) => {
    queryClient.setQueryDefaults(accountKeys.preferences("research-test-user"), { staleTime: Infinity });
    queryClient.setQueryData(accountKeys.preferences("research-test-user"), {
      theme_preference: "system",
      max_search_results: searchValue,
      max_perspective_count: perspectiveValue,
      is_persisted: true,
      created_at: null,
      updated_at: null,
    } as never);
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      id: "job-invalid-pref", project_id: "proj-101", workspace_id: "ws-1", topic: "Invalid preference fallback",
      engine_type: "native", status: "queued", idempotency_key: "idem-invalid-pref", created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(), polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
    });

    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    expect(screen.getByLabelText(/Evidence retrieval budget/i)).toHaveValue("10");
    expect(screen.getByLabelText(/Requested research perspectives/i)).toHaveValue("3");
    fireEvent.change(screen.getByPlaceholderText(/Describe the question, context, scope/i), { target: { value: "Invalid preference fallback" } });
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1));
    expect(submitSpy).toHaveBeenCalledWith("ws-1", expect.objectContaining({
      parameters: { max_search_results: 10, max_perspective_count: 3 },
    }));
  });

  it.each([1, 4])("accepts account perspective preference %s independently of historical recovery rules", async (perspectivePreference) => {
    queryClient.setQueryDefaults(accountKeys.preferences("research-test-user"), { staleTime: Infinity });
    queryClient.setQueryData(accountKeys.preferences("research-test-user"), {
      theme_preference: "system", max_search_results: 10, max_perspective_count: perspectivePreference,
      is_persisted: true, created_at: null, updated_at: null,
    });
    renderComponent();
    await screen.findByText("AI Safety Lab");
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    expect(screen.getByLabelText(/Requested research perspectives/i)).toHaveValue(String(perspectivePreference));
  });

  it("keeps valid recovered historical settings ahead of malformed cached preferences", async () => {
    const sourceId = "11111111-1111-4111-8111-111111111118";
    queryClient.setQueryDefaults(accountKeys.preferences("research-test-user"), { staleTime: Infinity });
    queryClient.setQueryData(accountKeys.preferences("research-test-user"), {
      theme_preference: "system", max_search_results: "29", max_perspective_count: false,
      is_persisted: true, created_at: null, updated_at: null,
    } as never);
    vi.spyOn(researchApi, "getJob").mockResolvedValue({
      id: sourceId, project_id: "proj-101", workspace_id: "ws-1", topic: "Recovered values win", engine_type: "native",
      status: "completed", idempotency_key: "original-idem", created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
      execution_parameters: { max_search_results: 21, max_perspective_count: 6 },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={sourceId} />
      </QueryClientProvider>
    );
    expect(await screen.findByText("Advanced settings are prefilled from the original research.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    expect(screen.getByLabelText(/Evidence retrieval budget/i)).toHaveValue("21");
    expect(screen.getByLabelText(/Requested research perspectives/i)).toHaveValue("6");
  });

  it("references Start New Research in Edit Research unknown-outcome guidance", async () => {
    const sourceId = "11111111-1111-4111-8111-111111111119";
    vi.spyOn(researchApi, "getJob").mockResolvedValue({
      id: sourceId, project_id: "proj-101", workspace_id: "ws-1", topic: "Edit outcome topic", engine_type: "native",
      status: "completed", idempotency_key: "original-idem", created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      polished_article: null, draft_article: null, error_message: null, execution_time_seconds: null,
      execution_parameters: { max_search_results: 14, max_perspective_count: 4 },
    });
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockRejectedValue(new Error("connection lost"));
    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={sourceId} />
      </QueryClientProvider>
    );
    expect(await screen.findByText("Create a new research from an existing one")).toBeDefined();
    await waitFor(() => expect(screen.getByRole("button", { name: "Start New Research" })).not.toBeDisabled());
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/Choose Start New Research again to safely retry the same request/i)).toBeDefined();
    expect(screen.queryByText(/Choose Start Research again/i)).toBeNull();
  });

  it("disables submit button during submission to prevent duplicate double-submits", async () => {
    let resolvePromise: (value: unknown) => void;
    const slowPromise = new Promise((resolve) => {
      resolvePromise = resolve;
    });

    vi.spyOn(researchApi, "submitJob").mockImplementation(() => slowPromise as any);

    const { container } = renderComponent();
    await screen.findByText("AI Safety Lab");

    const textarea = screen.getByPlaceholderText(/Describe the question, context, scope/i);
    fireEvent.change(textarea, { target: { value: "Latent Reasoning" } });

    const form = container.querySelector("form")!;
    fireEvent.submit(form);

    // During submission, button text changes and button is disabled
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Submitting research/i })).toBeDefined();
      expect(screen.getByRole("button", { name: /Submitting research/i })).toHaveProperty(
        "disabled",
        true
      );
    });

    // Resolve the promise
    resolvePromise!({
      id: "job-1",
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: "Latent Reasoning",
      engine_type: "storm",
      status: "queued",
      idempotency_key: "k-1",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });
  });

  it("requires explicit engine replacement acknowledgement during retired-engine recovery", async () => {
    const failedJobId = "11111111-1111-4111-8111-111111111111";
    vi.spyOn(researchApi, "getJob").mockResolvedValueOnce({
      id: failedJobId,
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: "Recovered Legacy Research Topic",
      engine_type: "storm",
      status: "failed",
      idempotency_key: "k-failed",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: "Worker failed",
      execution_time_seconds: null,
    });
    const submitSpy = vi.spyOn(researchApi, "submitJob");

    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer
          workspaceId="ws-1"
          recoveryJobId={failedJobId}
        />
      </QueryClientProvider>
    );

    expect(await screen.findByText(/Original engine cannot be reused/i)).toBeDefined();
    expect(screen.getByText(/The original storm engine is retired/i)).toBeDefined();

    const submitButton = screen.getByRole("button", {
      name: /Create new research/i,
    }) as HTMLButtonElement;
    expect(submitButton.disabled).toBe(true);

    fireEvent.submit(container.querySelector("form")!);
    expect(submitSpy).not.toHaveBeenCalled();

    const checkbox = screen.getByRole("checkbox");
    fireEvent.click(checkbox);
    expect((checkbox as HTMLInputElement).checked).toBe(true);
    expect(submitButton.disabled).toBe(false);
  });

  it("keeps advanced settings collapsed until requested and exposes an accessible disclosure", async () => {
    renderComponent();
    await screen.findByLabelText(/Research project/i);
    const disclosure = screen.getByRole("button", { name: /Advanced settings/i });
    expect(disclosure.getAttribute("aria-expanded")).toBe("false");
    const panel = document.getElementById("advanced-research-settings") as HTMLDivElement;
    expect(panel.hidden).toBe(true);
    fireEvent.click(disclosure);
    expect(disclosure.getAttribute("aria-expanded")).toBe("true");
    expect(panel.hidden).toBe(false);
    expect(screen.getByText(/Influences local passage and web retrieval budgets/i)).toBeDefined();
    expect(screen.getByText(/does not guarantee an exact number/i)).toBeDefined();
    const retrievalSlider = screen.getByLabelText(/Evidence retrieval budget/i) as HTMLInputElement;
    fireEvent.change(retrievalSlider, { target: { value: "14" } });
    fireEvent.click(disclosure);
    expect(panel.hidden).toBe(true);
    fireEvent.click(disclosure);
    expect((screen.getByLabelText(/Evidence retrieval budget/i) as HTMLInputElement).value).toBe("14");
    fireEvent.click(screen.getByRole("button", { name: /Reset advanced settings/i }));
    expect(screen.getByLabelText(/Evidence retrieval budget/i)).toHaveValue("13");
    expect(screen.getByLabelText(/Requested research perspectives/i)).toHaveValue("5");
  });

  it("preserves full 100k topic, locks original project, discloses project docs, and submits new independent job in Edit Research mode", async () => {
    const sourceId = "11111111-1111-4111-8111-111111111111";
    const full100k = `Edit Topic\n\n${"z".repeat(99_988)}`;
    expect(full100k.length).toBe(100_000);
    const originalJob = {
      id: sourceId,
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: full100k,
      engine_type: "native" as const,
      status: "completed" as const,
      idempotency_key: "original-idem-1",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: "# Report",
      draft_article: null,
      error_message: null,
      execution_time_seconds: 120,
      execution_parameters: { max_search_results: 20, max_perspective_count: 6 },
    };
    vi.spyOn(researchApi, "getJob").mockResolvedValue(originalJob);
    const submitSpy = vi.spyOn(researchApi, "submitJob").mockResolvedValue({
      ...originalJob,
      id: "22222222-2222-4222-8222-222222222222",
      status: "queued",
      idempotency_key: "new-idem-2",
      polished_article: null,
    });

    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={sourceId} />
      </QueryClientProvider>
    );

    expect(await screen.findByText("Create a new research from an existing one")).toBeDefined();
    expect(screen.getByText("Your original research, reports and citations will remain unchanged.")).toBeDefined();
    expect(screen.getByText("Advanced settings are prefilled from the original research.")).toBeDefined();
    expect(screen.getByText("The new research will use the project's currently eligible indexed documents.")).toBeDefined();

    const projectInput = screen.getByLabelText(/Research project/i) as HTMLInputElement;
    expect(projectInput.readOnly).toBe(true);
    expect(projectInput.value).toBe("AI Safety Lab");

    const topicBox = screen.getByRole("textbox", { name: /What would you like to research/i }) as HTMLTextAreaElement;
    expect(topicBox.value).toBe(full100k);
    expect(submitSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    const searchSlider = screen.getByLabelText(/Evidence retrieval budget/i) as HTMLInputElement;
    const perspSlider = screen.getByLabelText(/Requested research perspectives/i) as HTMLInputElement;
    expect(searchSlider.value).toBe("20");
    expect(perspSlider.value).toBe("6");

    // User edits topic & search slider; background refetches must not overwrite user edits
    fireEvent.change(topicBox, { target: { value: "Updated follow-up question" } });
    fireEvent.change(searchSlider, { target: { value: "24" } });
    queryClient.setQueryData(workspaceKeys.researchJob("ws-1", sourceId), {
      ...originalJob,
      topic: "Changed cache topic",
      execution_parameters: { max_search_results: 15, max_perspective_count: 7 },
    });
    await waitFor(() => expect(topicBox.value).toBe("Updated follow-up question"));
    expect(searchSlider.value).toBe("24");
    expect(originalJob.topic).toBe(full100k);

    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(submitSpy).toHaveBeenCalledTimes(1));
    const submittedPayload = submitSpy.mock.calls[0][1];
    expect(submittedPayload.project_id).toBe("proj-101");
    expect(submittedPayload.topic).toBe("Updated follow-up question");
    expect(submittedPayload.engine_type).toBe("native");
    expect(submittedPayload.idempotency_key).toBeTruthy();
    expect(submittedPayload.idempotency_key).not.toBe("original-idem-1");
    expect(submittedPayload.parameters).toEqual({ max_search_results: 24, max_perspective_count: 6 });
  });

  it("handles partial, ambiguous, invalid, and missing advanced settings fallback cleanly without clamping", async () => {
    const sourceId = "11111111-1111-4111-8111-111111111112";
    vi.spyOn(researchApi, "getJob")
      .mockResolvedValueOnce({
        id: sourceId,
        project_id: "proj-101",
        workspace_id: "ws-1",
        topic: "Partial recovery topic",
        engine_type: "native",
        status: "completed",
        idempotency_key: "k-p",
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        polished_article: null,
        draft_article: null,
        error_message: null,
        execution_time_seconds: null,
        execution_parameters: { max_search_results: 22, max_perspective_count: null },
      })
      .mockResolvedValueOnce({
        id: sourceId,
        project_id: "proj-101",
        workspace_id: "ws-1",
        topic: "Out of bounds fallback topic",
        engine_type: "native",
        status: "failed",
        idempotency_key: "k-none",
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        polished_article: null,
        draft_article: null,
        error_message: null,
        execution_time_seconds: null,
        execution_parameters: { max_search_results: 99, max_perspective_count: 4 },
      });

    const partialView = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={sourceId} />
      </QueryClientProvider>
    );
    expect(await screen.findByText(/Evidence retrieval budget is prefilled from the original research\. Requested research perspectives uses your current default\./i)).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    expect((screen.getByLabelText(/Evidence retrieval budget/i) as HTMLInputElement).value).toBe("22");
    expect((screen.getByLabelText(/Requested research perspectives/i) as HTMLInputElement).value).toBe("5");
    partialView.unmount();

    queryClient.clear();
    render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={sourceId} />
      </QueryClientProvider>
    );
    expect(await screen.findByText("Original advanced settings are unavailable. Your current defaults are being used.")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: /Advanced settings/i }));
    expect((screen.getByLabelText(/Evidence retrieval budget/i) as HTMLInputElement).value).toBe("13");
    expect((screen.getByLabelText(/Requested research perspectives/i) as HTMLInputElement).value).toBe("5");
  });

  it("blocks invalid, cross-workspace, and active source research in Edit Research mode", async () => {
    const activeId = "11111111-1111-4111-8111-111111111113";
    const badView = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId="not-a-uuid" />
      </QueryClientProvider>
    );
    expect(await screen.findByText(/This edit research link is invalid/i)).toBeDefined();
    badView.unmount();

    vi.spyOn(researchApi, "getJob").mockResolvedValueOnce({
      id: activeId,
      project_id: "proj-101",
      workspace_id: "ws-other",
      topic: "Cross workspace topic",
      engine_type: "native",
      status: "completed",
      idempotency_key: "k-x",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });
    const crossWsView = render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={activeId} />
      </QueryClientProvider>
    );
    expect(await screen.findByText(/The original research job could not be accessed in this workspace/i)).toBeDefined();
    crossWsView.unmount();

    queryClient.clear();
    vi.spyOn(researchApi, "getJob").mockResolvedValueOnce({
      id: activeId,
      project_id: "proj-101",
      workspace_id: "ws-1",
      topic: "Still active topic",
      engine_type: "native",
      status: "running",
      idempotency_key: "k-act",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      polished_article: null,
      draft_article: null,
      error_message: null,
      execution_time_seconds: null,
    });
    render(
      <QueryClientProvider client={queryClient}>
        <ResearchComposer workspaceId="ws-1" prefillJobId={activeId} />
      </QueryClientProvider>
    );
    expect(await screen.findByText(/Active or unsupported research cannot be edited/i)).toBeDefined();
    expect(screen.queryByRole("button", { name: "Start New Research" })).toBeNull();
  });
});
