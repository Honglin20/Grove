// Grove's dashboard scripts are classic scripts that share one global (``window.Grove``), loaded in order and
// never built. These are the recommended rules, the ones that keep such scripts honest, and the size limits of
// docs/web/pages.md: a function of at most 60 lines and complexity 15, nesting at most 4 deep.
import js from "@eslint/js";
import globals from "globals";

export default [
  // The vendored libraries are published builds, and the icon table is written by tools/gen_icons.py
  { ignores: ["src/grove/web/static/vendor/**", "src/grove/web/static/js/05-icons.js"] },
  js.configs.recommended,
  {
    files: ["src/grove/web/static/js/*.js"],
    languageOptions: { ecmaVersion: 2023, sourceType: "script", globals: { ...globals.browser } },
    rules: {
      // correctness
      "no-shadow": "error",
      "no-shadow-restricted-names": "error",
      "no-unused-vars": ["error", { args: "none", caughtErrors: "none" }],
      "no-use-before-define": ["error", { functions: false, classes: true, variables: true, allowNamedExports: true }],
      "no-unused-expressions": "error",
      "no-return-assign": "error",
      "no-sequences": "error",
      "no-self-compare": "error",
      "no-unsafe-negation": "error",
      "no-useless-return": "error",
      "no-useless-catch": "error",
      "no-throw-literal": "error",
      "no-implied-eval": "error",
      "no-new-wrappers": "error",
      "no-script-url": "error",
      "no-proto": "error",
      "no-debugger": "error",
      "no-console": "error",
      "no-alert": "error",
      eqeqeq: ["error", "always", { null: "ignore" }],
      "no-var": "error",
      "prefer-const": "error",
      "prefer-template": "error",
      "object-shorthand": "error",
      "prefer-object-has-own": "error",
      "no-useless-escape": "error",
      radix: "error",
      // size: a function of at most 60 lines and complexity 15 (an IIFE that wraps a whole part is not counted)
      complexity: ["error", 15],
      "max-lines-per-function": ["error", { max: 60, skipBlankLines: true, skipComments: true, IIFEs: false }],
      "max-depth": ["error", 4],
      "max-params": ["error", 6],
      "max-lines": ["error", { max: 500, skipBlankLines: true, skipComments: true }],
    },
  },
];
