/** Import rules for the layout AGENTS.md describes. */

/**
 * The layers of `src/lib/`, lowest first, each with what it may import.
 * `routes.ts` holds what is open, as the stores hold the rest of the client
 * state, so the two read each other; nothing else imports upward.
 *
 * @type {Record<string, { path: string; may: string[] }>}
 */
const LAYERS = {
  utils: { path: "^src/lib/utils/", may: ["utils"] },
  rest: { path: "^src/lib/rest/", may: ["utils", "rest"] },
  state: {
    path: "^src/lib/(stores/|router/routes[.]ts$)",
    may: ["utils", "rest", "state"],
  },
  realtime: { path: "^src/lib/realtime/", may: ["utils", "rest", "state", "realtime"] },
  features: {
    path: "^src/lib/features/",
    may: ["utils", "rest", "state", "realtime", "features"],
  },
  auth: { path: "^src/lib/auth/", may: ["utils", "rest", "state", "realtime", "features", "auth"] },
  views: {
    path: "^src/lib/(components|popups|router/pages)/",
    may: ["utils", "rest", "state", "realtime", "features", "auth", "views"],
  },
};
const LIB = "^src/lib/";
const LAYER_PATHS = Object.values(LAYERS).map((layer) => layer.path);
const PAGES = "^src/lib/router/pages/";
/** The folders grouped by feature, each with a folder per feature. */
const BY_FEATURE = "(components|features|utils)";

/** @type {import('dependency-cruiser').IConfiguration} */
export default {
  forbidden: [
    {
      // Pages load through dynamic imports, which is what lets every view
      // reach the typed router, so only static imports can form a cycle.
      name: "no-static-cycles",
      severity: "error",
      // CriteriaEditor renders its own nested groups.
      from: { pathNot: "CriteriaEditor[.]svelte$" },
      to: { circular: true, viaOnly: { dependencyTypesNot: ["dynamic-import", "type-only"] } },
    },
    {
      name: "every-module-has-a-layer",
      severity: "error",
      from: { path: LIB, pathNot: LAYER_PATHS },
      to: {},
    },
    ...Object.entries(LAYERS).map(([name, layer]) => ({
      name: `${name}-imports-only-lower-layers`,
      severity: "error",
      from: { path: layer.path },
      to: {
        path: LIB,
        // The route table loads each page, which is how a page is opened.
        pathNot: [
          ...layer.may.map((allowed) => LAYERS[allowed].path),
          ...(name === "state" ? [PAGES] : []),
        ],
      },
    })),
    {
      // A module at the top of a folder serves several features, so it
      // builds on none of them; src/test/architecture/layers.test.ts keeps
      // the feature folders themselves in one direction.
      name: "shared-modules-use-no-feature-folder",
      severity: "error",
      from: { path: `^src/lib/${BY_FEATURE}/[^/]+$` },
      to: { path: "^src/lib/$1/[^/]+/" },
    },
    {
      name: "the-route-table-loads-pages-lazily",
      severity: "error",
      from: { path: "^src/lib/router/routes[.]ts$" },
      to: { path: PAGES, dependencyTypesNot: ["dynamic-import"] },
    },
    {
      // Pure helpers compute; reaching the server is what makes code a feature.
      name: "utils-never-reach-the-server",
      severity: "error",
      from: { path: LAYERS.utils.path },
      to: {
        path: ["^src/generated/rest/(?!types[.]gen)", "node_modules/@tanstack/svelte-query/"],
        dependencyTypesNot: ["type-only"],
      },
    },
    {
      name: "no-unresolvable-imports",
      severity: "error",
      from: {},
      // A Vite plugin's virtual module exists only in the build, and the
      // plugin's client types only for the type check, which resolves them.
      to: { couldNotResolve: true, pathNot: ["^virtual:", "^vite-plugin-pwa/vanillajs$"] },
    },
    {
      name: "the-app-never-imports-tests",
      severity: "error",
      from: { pathNot: "^src/test/" },
      to: { path: "^src/test/" },
    },
    {
      name: "the-library-never-imports-the-app",
      severity: "error",
      from: { path: LIB },
      to: { path: "^src/[^/]+[.](svelte|ts)$" },
    },
    {
      name: "only-the-router-imports-pages",
      severity: "error",
      from: { path: "^src/lib/(components|popups)/" },
      to: { path: PAGES },
    },
  ],
  options: {
    tsPreCompilationDeps: true,
    tsConfig: { fileName: "tsconfig.app.json" },
    doNotFollow: { path: ["node_modules", "^src/generated/"] },
    exclude: { path: "^src/test/" },
    enhancedResolveOptions: {
      extensions: [".ts", ".svelte", ".js", ".svelte.ts"],
      // As Vite resolves a package: its exports, under the browser's conditions.
      exportsFields: ["exports"],
      conditionNames: ["svelte", "browser", "import", "default"],
      mainFields: ["svelte", "module", "main"],
    },
  },
};
