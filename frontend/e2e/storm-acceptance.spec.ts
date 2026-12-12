import { test, expect, Page, BrowserContext } from "@playwright/test";
import path from "path";
import fs from "fs";

test.describe.configure({ mode: "serial" });

test.describe("AXIOM — Phase 5.5-D Browser E2E Acceptance Suite", () => {
  const testRunId = Math.random().toString(36).substring(2, 10);
  const userEmail = `playwright_e2e_${testRunId}@example.com`;
  const userPassword = "SecurePassword123!";
  const userFullName = `Playwright E2E User ${testRunId}`;
  const workspaceName = `E2E Workspace ${testRunId}`;
  const projectName = `E2E Quantum Project ${testRunId}`;
  const researchTopic = "Superconducting Quantum Circuit Resonators for Fault-Tolerant Computing";

  let sharedContext: BrowserContext;
  let page: Page;

  let createdWorkspaceId = "";
  let createdJobId = "";
  const resultsDir = path.resolve(process.cwd(), "test-results", "p55d");
  const consoleErrors: string[] = [];
  const networkRequests: { url: string; status: number; method: string }[] = [];

  test.beforeAll(async ({ browser }) => {
    if (!fs.existsSync(resultsDir)) {
      fs.mkdirSync(resultsDir, { recursive: true });
    }
    sharedContext = await browser.newContext({
      baseURL: "http://localhost:3000",
      acceptDownloads: true,
    });
    page = await sharedContext.newPage();

    page.on("console", (msg) => {
      if (msg.type() === "error") {
        consoleErrors.push(`[CONSOLE ERROR] ${msg.text()}`);
      }
    });

    page.on("response", (res) => {
      networkRequests.push({
        url: res.url(),
        status: res.status(),
        method: res.request().method(),
      });
    });
  });

  test.afterAll(async () => {
    // Write summary report JSON
    const summaryData = {
      testRunId,
      userEmail,
      workspaceId: createdWorkspaceId,
      jobId: createdJobId,
      completedAt: new Date().toISOString(),
      screenshotsCaptured: [
        "scenario_a_initial_ui.png",
        "scenario_b_authenticated.png",
        "scenario_c_rehydrated.png",
        "scenario_d_workspace.png",
        "scenario_e_project.png",
        "scenario_f_research_submitted.png",
        "scenario_g_research_progress.png",
        "scenario_h_completed_report.png",
        "scenario_i_citations.png",
        "scenario_j_artifacts.png",
        "scenario_k_error_handling.png",
        "scenario_l_logout.png",
      ],
      totalConsoleErrors: consoleErrors.length,
      totalNetworkRequests: networkRequests.length,
    };
    fs.writeFileSync(
      path.join(resultsDir, "e2e-summary.json"),
      JSON.stringify(summaryData, null, 2),
      "utf-8"
    );

    if (sharedContext) {
      await sharedContext.close();
    }
  });

  // --------------------------------------------------------------------------
  // Scenario A — Application Startup and Initial UI
  // --------------------------------------------------------------------------
  test("Scenario A: Application Startup and Initial UI", async () => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => {
      pageErrors.push(err.message);
    });

    // 1. Navigate to landing page
    const response = await page.goto("/");
    expect(response?.status()).toBe(200);

    // 2. Verify page shell and branding
    await expect(page).toHaveTitle(/AXIOM/i);
    const heroHeading = page.locator("h1");
    await expect(heroHeading).toContainText("AXIOM Research Intelligence");

    // 3. Verify sign-in action button
    const signInBtn = page.locator("a:has-text('Sign In to Workspace')");
    await expect(signInBtn).toBeVisible();

    // 4. Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_a_initial_ui.png"),
      fullPage: true,
    });

    // 5. Verify no fatal uncaught JavaScript runtime errors occurred on landing
    expect(pageErrors.length).toBe(0);
  });

  // --------------------------------------------------------------------------
  // Scenario B — User Registration and Login
  // --------------------------------------------------------------------------
  test("Scenario B: User Registration and Login Interface", async () => {
    // 1. Inspect direct registration URL
    const registerResponse = await page.goto("/register");
    const registerStatus = registerResponse?.status();
    console.log(`[INFO] Direct /register route HTTP status: ${registerStatus}`);

    // 2. Register unique user via real browser context calling /api/v1/auth/register
    const registrationResult = await page.evaluate(
      async ({ email, password, full_name }) => {
        const res = await fetch("/api/v1/auth/register", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email, password, full_name }),
        });
        return { status: res.status, data: await res.json() };
      },
      { email: userEmail, password: userPassword, full_name: userFullName }
    );

    expect(registrationResult.status).toBe(201);
    expect(registrationResult.data.email).toBe(userEmail);
    expect(registrationResult.data.id).toBeDefined();

    // 3. Navigate through the actual UI login page
    await page.goto("/login");
    await expect(page.locator("form")).toBeVisible();

    // 4. Enter credentials using real browser interaction
    await page.fill('input[type="email"]', userEmail);
    await page.fill('input[type="password"]', userPassword);

    // 5. Submit login form via browser button click
    const submitBtn = page.locator('button[type="submit"]:has-text("Sign In")');
    await submitBtn.click();

    // 6. Verify successful authentication and redirection to /workspaces
    await page.waitForURL("**/workspaces", { timeout: 15000 });
    await expect(page.locator("h1:has-text('Workspaces')")).toBeVisible();

    // 7. Verify security: HttpOnly refresh token cookie
    const cookies = await sharedContext.cookies();
    const refreshCookie = cookies.find((c) => c.name === "axiom_refresh_token");
    expect(refreshCookie).toBeDefined();
    expect(refreshCookie?.httpOnly).toBe(true);
    expect(refreshCookie?.path).toBe("/api");
    expect(refreshCookie?.sameSite).toBe("Lax");

    // 8. Verify security: No tokens in browser localStorage or sessionStorage
    const storageAudit = await page.evaluate(() => {
      return {
        localTokens: Object.keys(localStorage).filter(
          (k) => k.includes("token") || k.includes("secret") || k.includes("auth")
        ),
        sessionTokens: Object.keys(sessionStorage).filter(
          (k) => k.includes("token") || k.includes("secret") || k.includes("auth")
        ),
      };
    });
    expect(storageAudit.localTokens.length).toBe(0);
    expect(storageAudit.sessionTokens.length).toBe(0);

    // 9. Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_b_authenticated.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario C — Session Persistence and Refresh
  // --------------------------------------------------------------------------
  test("Scenario C: Session Persistence and Refresh", async () => {
    await page.goto("/workspaces");
    await expect(page.locator("h1:has-text('Workspaces')")).toBeVisible();

    // 1. Reload page to test session rehydration from HttpOnly cookie
    await page.reload();
    await expect(page.locator("h1:has-text('Workspaces')")).toBeVisible({ timeout: 10000 });

    // Verify user profile rendered in header
    const headerUser = page.locator(`text=${userFullName}`);
    await expect(headerUser).toBeVisible();

    // 2. Trigger session refresh through BFF route from browser context
    const refreshResult = await page.evaluate(async () => {
      const res = await fetch("/api/auth/refresh", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "XMLHttpRequest",
        },
      });
      return { status: res.status, data: await res.json() };
    });

    expect(refreshResult.status).toBe(200);
    expect(refreshResult.data.access_token).toBeDefined();

    // Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_c_rehydrated.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario D — Workspace Management
  // --------------------------------------------------------------------------
  test("Scenario D: Workspace Creation & Persistence", async () => {
    await page.goto("/workspaces");

    // 1. Click "Create Workspace" button
    const createWsBtn = page.locator("button:has-text('Create Workspace')").first();
    await createWsBtn.click();

    // 2. Fill in workspace details
    await page.fill('input[placeholder*="AI Safety Lab"]', workspaceName);
    await page.fill('input[placeholder*="Brief summary"]', "Playwright automated test workspace");

    // 3. Submit creation form
    const submitBtn = page.locator('button[type="submit"]:has-text("Create")');
    await submitBtn.click();

    // 4. Wait for redirection to workspace dashboard /w/[workspaceId]
    await page.waitForURL(/\/w\/[a-f0-9-]+/, { timeout: 15000 });
    const url = page.url();
    const wsIdMatch = url.match(/\/w\/([a-f0-9-]+)/);
    expect(wsIdMatch).not.toBeNull();
    createdWorkspaceId = wsIdMatch![1];

    // 5. Verify workspace dashboard elements
    await expect(page.locator("h1:has-text('Workspace Overview')")).toBeVisible();

    // 6. Reload and verify persistence
    await page.reload();
    await expect(page.locator("h1:has-text('Workspace Overview')")).toBeVisible({ timeout: 10000 });

    // Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_d_workspace.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario E — Project Management
  // --------------------------------------------------------------------------
  test("Scenario E: Project Creation & Persistence", async () => {
    await page.goto(`/w/${createdWorkspaceId}`);

    // 1. Locate and click "New Project" button in Projects section
    const newProjBtn = page.locator('button:has-text("New Project")');
    await newProjBtn.click();

    // 2. Fill in project details
    await page.fill('input[placeholder*="LLM Inference Optimization"]', projectName);
    await page.fill('input[placeholder*="Scope, methodologies"]', "Quantum computing investigations");

    // 3. Submit project creation form
    const createProjBtn = page.locator('button[type="submit"]:has-text("Create Project")');
    await createProjBtn.click();

    // 4. Verify project appears in project cards
    const projectCard = page.locator(`h3:has-text("${projectName}"), a:has-text("${projectName}")`).first();
    await expect(projectCard).toBeVisible({ timeout: 10000 });

    // 5. Reload and verify persistence
    await page.reload();
    await expect(page.locator(`text=${projectName}`).first()).toBeVisible({ timeout: 10000 });

    // Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_e_project.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario F — Research Submission
  // --------------------------------------------------------------------------
  test("Scenario F: Research Submission via Quick Research Panel", async () => {
    await page.goto(`/w/${createdWorkspaceId}`);

    // 1. Fill topic in QuickResearchPanel
    const topicTextarea = page.locator("#quick-topic");
    await topicTextarea.fill(researchTopic);

    // 2. Project should be automatically selected
    const projectSelect = page.locator("#quick-project");
    await expect(projectSelect).toBeVisible();

    // 3. Submit research inquiry
    const startResearchBtn = page.locator('button[type="submit"]:has-text("Start Research")');
    await startResearchBtn.click();

    // 4. Verify navigation to research detail page /w/[workspaceId]/research/[jobId]
    await page.waitForURL(/\/w\/[a-f0-9-]+\/research\/[a-f0-9-]+/, { timeout: 15000 });
    const url = page.url();
    const jobIdMatch = url.match(/\/research\/([a-f0-9-]+)/);
    expect(jobIdMatch).not.toBeNull();
    createdJobId = jobIdMatch![1];

    // 5. Verify research job view elements
    await expect(page.locator(`h1:has-text("${researchTopic}")`)).toBeVisible();

    // Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_f_research_submitted.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario G — Live Research Progress Through SSE
  // --------------------------------------------------------------------------
  test("Scenario G: Live SSE Event Streaming and Progress Updates", async () => {
    await page.goto(`/w/${createdWorkspaceId}/research/${createdJobId}`);

    // 1. Verify timeline tab is active
    const timelineTab = page.locator('button:has-text("Live Timeline")');
    await expect(timelineTab).toBeVisible();

    // 2. Monitor real-time status updates: wait for completion status badge
    // The background Celery worker processes deterministic engine in ~3-10s
    const completedBadge = page.locator("span:has-text('COMPLETED'), span:has-text('Completed')").first();
    await expect(completedBadge).toBeVisible({ timeout: 45000 });

    // 3. Verify Execution Timeline header and event items appeared on the timeline
    await expect(page.locator("h3:has-text('Execution Timeline')")).toBeVisible({ timeout: 10000 });
    const timelineEvents = page.locator("div.relative.flex.items-start");
    await expect(timelineEvents.first()).toBeVisible({ timeout: 10000 });

    // Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_g_research_progress.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario H — Completed Research Report
  // --------------------------------------------------------------------------
  test("Scenario H: Completed Research Report Reader", async () => {
    await page.goto(`/w/${createdWorkspaceId}/research/${createdJobId}`);

    // 1. Switch to "Compiled Report" tab
    const reportTab = page.locator('button:has-text("Compiled Report")');
    await reportTab.click();

    // 2. Verify report container and rendered markdown content
    const reportContainer = page.locator("div.prose, div.report-content, article");
    await expect(reportContainer.first()).toBeVisible({ timeout: 10000 });

    // 3. Verify article text contains topic
    await expect(page.locator(`text=${researchTopic}`).first()).toBeVisible();

    // 4. Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_h_completed_report.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario I — Citations and Sources
  // --------------------------------------------------------------------------
  test("Scenario I: Citations and References View", async () => {
    await page.goto(`/w/${createdWorkspaceId}/research/${createdJobId}`);

    // Switch to Report tab where citations are rendered
    const reportTab = page.locator('button:has-text("Compiled Report")');
    await reportTab.click();

    // Verify Citations explorer or References heading exists
    const referencesSection = page.locator("h2:has-text('References')").first();
    await expect(referencesSection).toBeVisible({ timeout: 10000 });

    // Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_i_citations.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario J — Artifact Listing and Download
  // --------------------------------------------------------------------------
  test("Scenario J: Artifact Listing and Authenticated Download", async () => {
    await page.goto(`/w/${createdWorkspaceId}/research/${createdJobId}`);

    // 1. Switch to "Artifacts & Downloads" tab
    const artifactsTab = page.locator('button:has-text("Artifacts & Downloads")');
    await artifactsTab.click();

    // 2. Verify artifact card for article.md
    const artifactItem = page.locator("text=article.md").first();
    await expect(artifactItem).toBeVisible({ timeout: 10000 });

    // 3. Trigger download via UI button and wait for Playwright download event + network response
    const downloadBtn = page.locator('button:has-text("Download article.md")');
    await expect(downloadBtn).toBeVisible();

    const [download, downloadResponse] = await Promise.all([
      page.waitForEvent("download"),
      page.waitForResponse((res) => res.url().includes("/download") && res.status() === 200),
      downloadBtn.click(),
    ]);

    // 4. Verify downloaded file properties
    expect(download.suggestedFilename()).toBe("article.md");
    const downloadedFilePath = path.join(resultsDir, "downloaded_article.md");
    await download.saveAs(downloadedFilePath);

    // 5. Verify downloaded content exists and matches article text
    expect(fs.existsSync(downloadedFilePath)).toBe(true);
    const content = fs.readFileSync(downloadedFilePath, "utf-8");
    expect(content.length).toBeGreaterThan(100);
    expect(content).toContain(researchTopic);

    // 6. Test unauthorized artifact access using the captured download URL
    const downloadUrl = downloadResponse.url();
    const unauthDownloadStatus = await page.evaluate(async (url) => {
      const dlRes = await fetch(url, { headers: { Authorization: "" } });
      return dlRes.status;
    }, downloadUrl);
    expect(unauthDownloadStatus).toBe(401);

    // 7. Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_j_artifacts.png"),
      fullPage: true,
    });
  });

  // --------------------------------------------------------------------------
  // Scenario K — Error and Recovery Behavior
  // --------------------------------------------------------------------------
  test("Scenario K: Error Handling & Recovery Boundaries", async ({ browser }) => {
    // 1. Invalid login credentials in separate page
    const incognitoContext = await browser.newContext({ baseURL: "http://localhost:3000" });
    const loginPage = await incognitoContext.newPage();
    await loginPage.goto("/login");
    await loginPage.fill('input[type="email"]', "nonexistent@example.com");
    await loginPage.fill('input[type="password"]', "WrongPassword123!");
    await loginPage.click('button[type="submit"]:has-text("Sign In")');

    // Error alert must appear
    const errorAlert = loginPage.getByRole("alert");
    await expect(errorAlert).toBeVisible({ timeout: 10000 });

    // Capture screenshot
    await loginPage.screenshot({
      path: path.join(resultsDir, "scenario_k_error_handling.png"),
      fullPage: true,
    });
    await incognitoContext.close();

    // 2. Protected route access while unauthenticated
    const unauthContext = await browser.newContext({ baseURL: "http://localhost:3000" });
    const unauthPage = await unauthContext.newPage();
    await unauthPage.goto("/workspaces");
    // Must redirect to /login
    await unauthPage.waitForURL("**/login**", { timeout: 10000 });
    expect(unauthPage.url()).toContain("/login");
    await unauthContext.close();
  });

  // --------------------------------------------------------------------------
  // Scenario L — Logout
  // --------------------------------------------------------------------------
  test("Scenario L: Logout & Session Invalidation", async () => {
    // Navigate to /workspaces where the global Header with user profile and Sign out button is active
    await page.goto("/workspaces");
    await expect(page.locator("h1:has-text('Workspaces')")).toBeVisible({ timeout: 10000 });

    // 1. Click "Sign out" button in header
    const signOutBtn = page.locator('button:has-text("Sign out")');
    await expect(signOutBtn).toBeVisible({ timeout: 10000 });
    await signOutBtn.click();

    // 2. Verify redirect to /login
    await page.waitForURL(/\/login/, { timeout: 10000 });
    expect(page.url()).toContain("/login");

    // 3. Verify cookies: refresh token cookie is invalidated or cleared
    const cookiesAfterLogout = await sharedContext.cookies();
    const refreshCookie = cookiesAfterLogout.find((c) => c.name === "axiom_refresh_token");
    expect(!refreshCookie || refreshCookie.value === "").toBe(true);

    // 4. Attempt to navigate back to /workspaces must be redirected to /login
    await page.goto("/workspaces");
    await page.waitForURL("**/login**", { timeout: 10000 });
    expect(page.url()).toContain("/login");

    // 5. Capture screenshot
    await page.screenshot({
      path: path.join(resultsDir, "scenario_l_logout.png"),
      fullPage: true,
    });
  });
});
