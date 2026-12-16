# MY AI Studio
The live frontend is index.html on GitHub Pages. Preserve RTL Arabic, mobile Safari, the owner login, local chat history and the cloud memory vault. Keep provider credentials in Worker secrets only.
The owner-only /api/agents route on my-ai-secure uses MY_AI_MEMORY. The isolated route snapshot tests/agents.mjs must match the deployed agentRoute. The test adapter mocks authentication and provider calls. Never deploy the adapter. Cloudflare version history contains the full Worker.
Run the Studio agent checks workflow before merging. Check resume, duplicate clicks, partial failure, quota and mobile layout. Record which checks used mocks. Do not run model-generated code on the server.
