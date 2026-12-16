import { defineConfig } from "@hey-api/openapi-ts";

/** Where the client is written; `generate-rest-client.ts --check` writes it elsewhere. */
export const output = {
  entryFile: false,
  path: "src/generated/rest",
};

export default defineConfig({
  input: "../openapi/overture.json",
  output,
  parser: {
    hooks: {
      operations: {
        // Reads that take a body too large for a query string are queries; every
        // other operation keeps the kind its method gives it.
        getKind: (operation) =>
          operation.method === "post" &&
          ["/api/collections/recommend-kind", "/api/library/filters/match"].includes(operation.path)
            ? ["query"]
            : undefined,
      },
    },
  },
  plugins: [
    {
      name: "@hey-api/client-fetch",
      runtimeConfigPath: "./src/lib/rest/transport.ts",
      // A failed request rejects, as the query helpers' do, so no caller can
      // read a failure as an empty answer.
      throwOnError: true,
    },
    "@hey-api/typescript",
    {
      name: "@hey-api/sdk",
      // The browser signs in with its session cookie, which it sends itself,
      // so the calls carry no security schemes to apply.
      auth: false,
      // A call answers with the response's data; failures reject instead.
      responseStyle: "data",
    },
    {
      // Generates `<operation>Options` / `<operation>Mutation` helpers, plus
      // tagged query keys. `tags: true` puts the operation's OpenAPI tags into
      // the query key so `rest/cache.ts` can invalidate by domain.
      name: "@tanstack/svelte-query",
      queryKeys: {
        tags: true,
      },
    },
  ],
});
