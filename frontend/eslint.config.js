// @ts-check
import js from "@eslint/js";
import pluginQuery from "@tanstack/eslint-plugin-query";
import sonarjs from "eslint-plugin-sonarjs";
import svelte from "eslint-plugin-svelte";
import unicorn from "eslint-plugin-unicorn";
import globals from "globals";
import tseslint from "typescript-eslint";
import svelteConfig from "./svelte.config.js";

// The package root re-exports every icon, and Vite compiles all of them
// for each test file and dev page that imports it.
const ICON_IMPORTS = {
  name: "@lucide/svelte",
  message: 'Import each icon from "@lucide/svelte/icons/<name>".',
};

const API_PATH_SELECTORS = [
  {
    // esquery ends a pattern at its first slash, so "/" is written \x2F.
    selector: String.raw`Literal[value=/^\x2Fapi(\x2F|$)/]`,
    message: "Build API paths in src/lib/rest from the generated types.",
  },
  {
    selector: String.raw`TemplateElement[value.raw=/^\x2Fapi(\x2F|$)/]`,
    message: "Build API paths in src/lib/rest from the generated types.",
  },
];

const SVELTE_LEGACY_DIRECTIVES = [
  {
    selector: 'SvelteDirective[kind="Class"]',
    message: "Use clsx-style arrays or objects in class={...} instead of class: directives.",
  },
  {
    selector: 'SvelteDirective[kind="Action"]',
    message: "Use {@attach ...} instead of use: actions.",
  },
  {
    selector: 'SvelteDirective[kind="EventHandler"]',
    message: "Use onclick={...} attributes instead of on: directives.",
  },
];

/** @type {import('eslint').Linter.Config[]} */
export default [
  js.configs.recommended,
  ...tseslint.configs.strictTypeChecked,
  ...tseslint.configs.stylisticTypeChecked,
  ...svelte.configs.recommended,
  // TanStack's own rules for query keys, clients and results.
  ...pluginQuery.configs["flat/recommended-strict"],
  // Modern, explicit JavaScript: standard library methods over hand-rolled ones.
  unicorn.configs.recommended,
  // Likely bugs, slow regular expressions and tests that check nothing.
  sonarjs.configs.recommended,
  {
    rules: {
      // Svelte renders a snippet, which returns nothing, where it is called.
      "sonarjs/no-use-of-empty-return-value": "off",
      // The markup chooses between texts and parts with ternaries.
      "sonarjs/no-nested-conditional": "off",
      // `??=` creates a value the first time it is read.
      "sonarjs/no-nested-assignment": "off",
      // `void` marks a promise left to run, and a value an effect depends on.
      "sonarjs/void-use": "off",
      // They misread a rune's type and a union; typescript-eslint's own rules read both.
      "sonarjs/different-types-comparison": "off",
      "sonarjs/function-return-type": "off",
      "sonarjs/no-unused-vars": "off",
      "sonarjs/no-alphabetical-sort": "off",
      // The API's types and Svelte's props use null for "none", as JSON does.
      "unicorn/no-null": "off",
      // Svelte components are PascalCase; modules are camelCase.
      "unicorn/filename-case": "off",
      // Fields and props are documented with `/** */` blocks, as JSDoc reads them.
      "unicorn/single-line-block-comment-style": "off",
      "unicorn/no-asterisk-prefix-in-documentation-comments": "off",
      // A name says what it is in its context: a prop `disabled`, a `req`uest.
      "unicorn/consistent-boolean-name": "off",
      "unicorn/name-replacements": "off",
      "unicorn/no-non-function-verb-prefix": "off",
      // A component's handlers assign its state, which lives at the top level.
      "unicorn/no-top-level-assignment-in-function": "off",
      // A function inside a component reads as part of it, beside what uses it.
      "unicorn/consistent-function-scoping": "off",
      // Field initializers run in order, and some read the fields before them.
      "unicorn/consistent-class-member-order": "off",
      // The page runs in a browser, where `window` names what it means.
      "unicorn/prefer-global-this": "off",
      // Prettier removes the parentheses this rule asks a nested ternary for.
      "unicorn/no-nested-ternary": "off",
      // Style alone: neither changes what the code does or how fast.
      "unicorn/prefer-simple-condition-first": "off",
      "unicorn/max-nested-calls": "off",
      // A binding's getter returns undefined to show nothing chosen.
      "unicorn/no-useless-undefined": ["error", { checkArrowFunctionBody: false }],
      // TypeScript checks a callback's parameters against what the method passes.
      "unicorn/no-array-callback-reference": "off",
      // A member of an awaited value reads as one step.
      "unicorn/no-await-expression-member": "off",
      // A promise started without waiting for it handles its rejection with `.catch`.
      "unicorn/prefer-await": "off",
      // A default covers undefined alone, where `?? fallback` covers null too.
      "unicorn/prefer-default-parameters": "off",
      // The ES2024 library the code is typed against has no iterator helpers.
      "unicorn/prefer-iterator-to-array": "off",
      // typescript-eslint's own rule checks this, letting strings sort as text.
      "unicorn/require-array-sort-compare": "off",
      // flatMap filters and maps in one step, keeping TypeScript's narrowing.
      "unicorn/no-unnecessary-array-flat-map": "off",
      // getElementById takes an ID as it is, where a selector needs it escaped.
      "unicorn/prefer-query-selector": "off",
      // A type alias sits at the top of its module, beside the others.
      "unicorn/prefer-smaller-scope": "off",
      // parseFloat reads the number a CSS length starts with, before its unit.
      "unicorn/prefer-number-coercion": "off",
    },
  },

  // Every rule reads the types; the project service finds each file's
  // tsconfig, and the config files outside one get the default project.
  {
    languageOptions: {
      globals: {
        ...globals.browser,
        ...globals.es2024,
      },
      parserOptions: {
        projectService: {
          allowDefaultProject: ["*.js", "*.mjs"],
        },
        extraFileExtensions: [".svelte"],
        tsconfigRootDir: import.meta.dirname,
      },
    },
  },

  // svelte-eslint-parser handles both .svelte component files and .svelte.ts/.svelte.js
  // module files (Svelte 5 rune stores). Without forwarding tseslint.parser here,
  // it defaults to plain JS parsing and chokes on TypeScript syntax like `import type`.
  {
    files: ["**/*.svelte", "**/*.svelte.ts"],
    languageOptions: {
      parserOptions: {
        parser: tseslint.parser,
        svelteConfig,
      },
    },
  },

  {
    rules: {
      // Override base JS rule with the TypeScript-aware version.
      // _ prefix exempts intentional ignores (e.g. `catch (_err)`, unused params).
      "@typescript-eslint/no-unused-vars": [
        "error",
        {
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
          caughtErrorsIgnorePattern: "^_",
        },
      ],

      "@typescript-eslint/no-floating-promises": "error",
      "@typescript-eslint/no-deprecated": "error",

      "no-console": ["error", { allow: ["error", "warn"] }],

      // Work left to do belongs in an issue, not in the code.
      "no-warning-comments": ["error", { terms: ["todo", "fixme", "xxx", "hack"] }],

      // Requests go through the generated SDK, so their paths and payloads
      // follow the backend contract; only the REST layer sends raw requests.
      "no-restricted-imports": [
        "error",
        {
          paths: [ICON_IMPORTS],
          patterns: [
            {
              group: ["**/rest/transport"],
              importNames: ["overtureFetch"],
              message: "Call the generated SDK from src/generated/rest instead.",
            },
          ],
        },
      ],
    },
  },

  {
    files: ["src/lib/rest/**", "src/test/**"],
    rules: {
      "no-restricted-imports": ["error", { paths: [ICON_IMPORTS] }],
    },
  },

  // An API path written by hand drifts from the routes it names; the REST
  // layer builds every one from the generated types.
  {
    files: ["src/**/*.ts"],
    ignores: ["src/lib/rest/**", "src/test/**"],
    rules: {
      "no-restricted-syntax": ["error", ...API_PATH_SELECTORS],
    },
  },
  {
    files: ["src/**/*.svelte"],
    ignores: ["src/test/**"],
    rules: {
      "no-restricted-syntax": ["error", ...API_PATH_SELECTORS, ...SVELTE_LEGACY_DIRECTIVES],
    },
  },
  {
    files: ["src/test/**/*.svelte"],
    rules: {
      "no-restricted-syntax": ["error", ...SVELTE_LEGACY_DIRECTIVES],
    },
  },

  // A value's type comes from a check: the guards in src/lib/utils/guards, or
  // `present` for one that is never missing.
  {
    files: ["src/**/*.{ts,svelte}", "scripts/**/*.ts"],
    ignores: ["src/test/**"],
    rules: {
      "@typescript-eslint/consistent-type-assertions": ["error", { assertionStyle: "never" }],
    },
  },

  // What the strict presets leave out. A switch over a union names every
  // member, so a new one is handled wherever it is matched.
  {
    rules: {
      "@typescript-eslint/switch-exhaustiveness-check": [
        "error",
        { considerDefaultExhaustiveForUnions: true },
      ],
      // `importOriginal<typeof import("…")>()` is how Vitest types a partial mock.
      "@typescript-eslint/consistent-type-imports": ["error", { disallowTypeAnnotations: false }],
      // Its fix turns `closest(…) as HTMLElement` into `closest(…)!`, which
      // loses the element type the assertion inferred.
      "@typescript-eslint/non-nullable-type-assertion-style": "off",
      "@typescript-eslint/consistent-type-exports": "error",
      "@typescript-eslint/no-import-type-side-effects": "error",
      "@typescript-eslint/prefer-readonly": "error",
      "@typescript-eslint/require-array-sort-compare": ["error", { ignoreStringArrays: true }],
      "@typescript-eslint/no-unnecessary-qualifier": "error",
      "@typescript-eslint/no-useless-empty-export": "error",
      "@typescript-eslint/promise-function-async": "error",
      "@typescript-eslint/method-signature-style": "error",
      "@typescript-eslint/no-confusing-void-expression": ["error", { ignoreArrowShorthand: true }],
      "@typescript-eslint/restrict-template-expressions": ["error", { allowNumber: true }],
      // `== null` matches null and undefined alike, as one check.
      eqeqeq: ["error", "always", { null: "ignore" }],
      "@typescript-eslint/consistent-type-definitions": ["error", "type"],
      // A prefetch drops its failure on purpose; the view that reads it shows it.
      "@typescript-eslint/no-empty-function": ["error", { allow: ["arrowFunctions"] }],
      // `||` on a string or flag treats "" and false as unset, which is meant.
      "@typescript-eslint/prefer-nullish-coalescing": [
        "error",
        { ignorePrimitives: { string: true, boolean: true } },
      ],
      "no-implicit-coercion": ["error", { boolean: false }],
      "no-param-reassign": "error",
      "no-else-return": ["error", { allowElseIf: false }],
      "no-lonely-if": "error",
      "no-useless-rename": "error",
      "no-useless-concat": "error",
      "no-useless-return": "error",
      "object-shorthand": "error",
      "prefer-template": "error",
      "prefer-object-spread": "error",
      "prefer-arrow-callback": "error",
      "no-var": "error",
      radix: "error",
      "no-self-compare": "error",
      "no-unmodified-loop-condition": "error",
      "no-unreachable-loop": "error",
      "no-promise-executor-return": "error",
      "no-constructor-return": "error",
      "array-callback-return": "error",
      "default-case-last": "error",
      "logical-assignment-operators": "error",
      "prefer-regex-literals": "error",
      "@typescript-eslint/default-param-last": "error",
      "@typescript-eslint/no-loop-func": "error",
      "@typescript-eslint/no-shadow": "error",
      "@typescript-eslint/no-unused-private-class-members": "error",
      "@typescript-eslint/strict-void-return": "error",
      "accessor-pairs": "error",
      "arrow-body-style": "error",
      // A body on a line of its own is in braces, so a second line joins it.
      curly: ["error", "multi-line"],
      "grouped-accessor-pairs": "error",
      "guard-for-in": "error",
      "no-alert": "error",
      "no-bitwise": "error",
      "no-caller": "error",
      "no-duplicate-imports": ["error", { allowSeparateTypeImports: true }],
      "no-eval": "error",
      "no-extend-native": "error",
      "no-extra-bind": "error",
      "no-iterator": "error",
      "no-labels": "error",
      "no-lone-blocks": "error",
      "no-multi-assign": "error",
      "no-multi-str": "error",
      "no-new": "error",
      "no-new-func": "error",
      "no-new-wrappers": "error",
      "no-object-constructor": "error",
      "no-proto": "error",
      "no-return-assign": "error",
      "no-sequences": "error",
      "no-template-curly-in-string": "error",
      "no-unneeded-ternary": "error",
      "no-useless-call": "error",
      "no-useless-computed-key": "error",
      "operator-assignment": "error",
      "prefer-exponentiation-operator": "error",
      "prefer-numeric-literals": "error",
      "prefer-object-has-own": "error",
      "symbol-description": "error",
      yoda: "error",
      "unicorn/no-async-promise-finally": "error",
      "unicorn/no-barrel-files": "error",
      "unicorn/no-missing-local-resource": "error",
      "unicorn/no-repeated-call-wrappers": "error",
      "unicorn/no-unnecessary-default-arguments": "error",
      "unicorn/no-unsafe-dom-html": "error",
      "unicorn/require-post-message-target-origin": "error",
      "no-restricted-globals": ["error", "isNaN", "isFinite", "event", "name", "length"],
    },
  },

  // typescript-eslint reads a component's markup without the types svelte2tsx
  // gives it, so callback parameters and attachment nodes there read as `any`;
  // svelte-check type-checks the markup instead.
  {
    files: ["**/*.svelte"],
    rules: {
      "@typescript-eslint/no-unsafe-argument": "off",
      "@typescript-eslint/no-unsafe-assignment": "off",
      "@typescript-eslint/no-unsafe-call": "off",
      "@typescript-eslint/no-unsafe-member-access": "off",
      "@typescript-eslint/no-unsafe-return": "off",
      // A generic from the script tag's `generics` reads as `any`, so these
      // rules would drop the other members of a union it is part of.
      "@typescript-eslint/no-redundant-type-constituents": "off",
      "@typescript-eslint/no-duplicate-type-constituents": "off",
      // It crashes on markup expressions, which have no function scope.
      "unicorn/no-useless-coercion": "off",
      // Class fields in .svelte.ts need $derived.by(() => this.x) so TypeScript
      // does not flag reading fields initialized later (TS2729); components use $derived(x).
      "svelte/prefer-derived-over-derived-by": "error",
    },
  },

  {
    files: ["**/*.svelte", "**/*.svelte.ts", "**/*.svelte.test.ts"],
    rules: {
      // `void value;` reads a value so an effect or derived depends on it.
      "@typescript-eslint/no-meaningless-void-operator": "off",
      // ESLint types a rune as returning its argument and a generic from the
      // `generics` attribute as its default, so it would strip casts and type
      // arguments that svelte-check needs.
      "@typescript-eslint/no-unnecessary-type-assertion": "off",
      "@typescript-eslint/no-unnecessary-type-arguments": "off",
      "svelte/block-lang": ["error", { script: "ts", style: null }],
      "svelte/button-has-type": "error",
      "svelte/no-target-blank": "error",
      "svelte/require-each-key": "error",
      "svelte/no-useless-mustaches": "error",
      "svelte/no-useless-children-snippet": "error",
      "svelte/no-unnecessary-state-wrap": "error",
      "svelte/prefer-writable-derived": "error",
      "svelte/prefer-svelte-reactivity": "error",
      "svelte/prefer-const": "error",
      "svelte/prefer-style-directive": "error",
      "svelte/shorthand-attribute": "error",
      "svelte/shorthand-directive": "error",
      "svelte/no-add-event-listener": "error",
      "svelte/no-dom-manipulating": "error",
      "svelte/no-inspect": "error",
      "svelte/no-at-const-tags": "error",
      "svelte/no-at-debug-tags": "error",
      "svelte/no-svelte-internal": "error",
      "svelte/infinite-reactive-loop": "error",
      "svelte/no-unused-props": "error",
      "svelte/no-unused-svelte-ignore": "error",
      "svelte/require-event-prefix": "error",
      "svelte/valid-compile": "error",
      "svelte/derived-has-same-inputs-outputs": "error",
      "svelte/no-ignored-unsubscribe": "error",
      "svelte/require-store-reactive-access": "error",
      "svelte/no-bind-value-on-checkable-inputs": "error",
      "svelte/no-conflicting-module-names": "error",
      "svelte/no-nested-style-tag": "error",
      "svelte/prefer-attribute-interpolation": "error",
      "svelte/valid-style-parse": "error",
    },
  },

  // Complexity limits, and a function or branch written twice in one file,
  // which the duplication check's token minimum lets through. ESLint counts
  // `&&`, `||` and `??` as branches, which Ruff's McCabe limit of 12 does
  // not; this limit only falls, towards that 12, as functions are split.
  {
    files: ["src/**/*.ts", "src/**/*.svelte"],
    ignores: ["src/test/**"],
    rules: {
      complexity: ["error", 16],
      "max-depth": ["error", 4],
      "max-params": ["error", 5],
      "sonarjs/cognitive-complexity": ["error", 17],
      "sonarjs/no-identical-functions": "error",
      "sonarjs/no-duplicated-branches": "error",
    },
  },

  {
    files: ["src/test/**"],
    rules: {
      // Mocks hand back untyped calls and bodies, and a test asserts what it
      // looks up exists by failing where it does not.
      "@typescript-eslint/no-non-null-assertion": "off",
      "@typescript-eslint/no-unsafe-assignment": "off",
      "@typescript-eslint/no-unsafe-member-access": "off",
      "@typescript-eslint/no-unsafe-return": "off",
      "@typescript-eslint/no-base-to-string": "off",
      "@typescript-eslint/unbound-method": "off",
      "@typescript-eslint/no-empty-function": "off",
      // Each skip names its reason, which this rule does not read.
      "sonarjs/no-skipped-tests": "off",
      // A mock answers with a promise whether or not it awaits anything.
      "@typescript-eslint/require-await": "off",
      // Test setup stands in for the browser: its globals, cookies and the
      // `this` of the APIs it imitates.
      "unicorn/no-global-object-property-assignment": "off",
      "unicorn/no-document-cookie": "off",
      "unicorn/no-this-outside-of-class": "off",
    },
  },

  // The build scripts run the project's own Bun.
  {
    files: ["scripts/**"],
    rules: {
      "sonarjs/no-os-command-from-path": "off",
      // The bundle check reads what the build writes, which a checkout does not have.
      "unicorn/no-missing-local-resource": ["error", { ignore: ["**/src/overture/frontend/**"] }],
    },
  },

  // A benchmark measures and asserts nothing.
  {
    files: ["src/test/bench/**"],
    rules: { "sonarjs/assertions-in-tests": "off" },
  },

  {
    ignores: [
      "src/generated/**",
      ".vitest/**",
      "coverage/**",
      "node_modules/**",
      "test-results/**",
      "playwright-report/**",
    ],
  },
];
