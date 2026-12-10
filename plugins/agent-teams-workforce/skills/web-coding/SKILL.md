---
name: web-coding
description: The owner's web and mobile coding rules for TypeScript, JavaScript, React, Next.js, React Native, Node.js, HTML, CSS, JSX and TSX — typed-by-construction code with no any and no unchecked assertions, unknown plus schema validation at every boundary, flat structure under a Cognitive Complexity of 7, promises always awaited or handled, only Error thrown with its cause, the Rules of React and Hooks, Server and Client Component boundaries, native mobile constraints, semantic HTML, token-based CSS, WCAG 2.2 AA accessibility, security and privacy, performance from evidence, and the lint (ESLint with typescript-eslint strictTypeChecked and the React Hooks rules), Prettier, strict tsc and runtime checks a change passes on the first run. Use whenever writing, editing, refactoring, reviewing, fixing or testing .ts, .tsx, .mts, .cts, .js, .jsx, .mjs or .cjs files, React components and hooks, Next.js routes, Server Actions and Route Handlers, React Native screens, Node.js scripts and servers, HTML or CSS, in the browser, on the server or on a device, operational tooling and test code included.
user-invocable: true
---

# Web and mobile: typed by construction

Write TypeScript as if every value's type were checked the moment you type it, because it is: the compiler runs with
every strict option on, and the linter runs the type-aware rule sets and the Rules of React. Code is correct when it
is written, so ESLint, Prettier and `tsc` confirm it and never correct it. Type all code by construction, operational
tooling and tests included.

These rules apply to every piece of TypeScript, JavaScript, JSX, HTML and CSS an agent writes, changes or reviews, in
a web application (Next.js), a mobile application (React Native), a Node.js service or script, or a shared package. A
reviewer judges the code against them.

Load `software-engineering` with this skill: it holds the language-neutral rules (read before writing, the smallest
complete change, refactoring through GitNexus). Where this skill states a more specific rule on the same subject,
follow this skill. For a CDK app written in TypeScript, also load `cdk-coding`. For a shell script, load
`shell-coding`. For Python, load `python-coding`.

## How to read this skill

- Every rule has one form: the instruction, then the reason where one is given, then at most one example.
- An example is two labelled code blocks, "Instead of" and "Write". The "Instead of" block shows the habit the rule
  bans. An example illustrates its rule; the rule covers every case its text describes, not only the case shown.
- Examples are shortened. A function in an example has no TSDoc comment and no precondition guard, and its imports
  and the types it names are trimmed, unless the rule is about them. Code you write carries all of them in full.
- Three rules are marked **CRITICAL**. The mark flags a rule the owner emphasised. It does not relax any unmarked
  rule.
- A section name in parentheses, such as (Error handling), names the section that states that subject in full.
- A lint rule or compiler option in parentheses, such as (`no-floating-promises`), names the check that reports a
  breach of the rule. It is there so a finding can be traced to the rule here. The rule is the reason to write the
  code that way, not the check.
- A rule under a framework heading (React, Next.js, React Native, Node.js) applies only in that environment. Every
  other rule applies everywhere. Never apply a browser, server or native rule to another environment.

## Habits to replace on sight

Replace these recurring habits on sight. Each row points to the section that states the rule in full.

| Do not | Do instead | Section |
|---|---|---|
| `any`, `as any`, `JSON.parse(text) as Order` | `unknown`, then a schema parse or a type guard | Types and strict type checking |
| `value!`, `as Order`, `as unknown as Order` | A check that narrows the value | Types and strict type checking |
| `doWork();` or `void doWork();` where `doWork` returns a promise | `await doWork();`, or `doWork().catch(reportFailure);` where nothing can await | Async and concurrency |
| `onClick={async () => { ... }}` | A synchronous handler that starts the work and handles its failure | Async and concurrency |
| `catch (error) { throw new Error("Save failed"); }` | `throw new Error("Saving the draft failed", { cause: error });` | Error handling |
| `value \|\| fallback` where `0`, `""` or `false` is valid | `value ?? fallback` | Language idioms |
| `` `Total: ${count}` `` with a number | `` `Total: ${String(count)}` `` | Language idioms |
| `onClick={() => setOpen(false)}` | `onClick={() => { setOpen(false); }}` | Language idioms |
| `items[0].name` | Check that the element exists first | Types and strict type checking |
| A `.js` function with no types | `// @ts-check` and JSDoc types on every function | Types and strict type checking |
| Deeply nested `if/else` blocks | Guard clauses and early returns | Structure and complexity |
| A hook after an early return or inside a condition | Every hook at the top of the component, then the guards | React |
| `useEffect` that copies props or state into state | Compute the value during render | React |
| `<div onClick>` as a button or link | `<button type="button">` or `<a href>` | HTML |
| `"use client"` at the top of every file | Client Components only where state, effects or browser APIs are needed | Next.js |
| `<div>` and `<span>` in React Native | `View`, `Text`, `Pressable` | React Native |
| `// eslint-disable-next-line`, `// @ts-expect-error` | Fix the code | Tooling and completion checks |
| Hardcoded strings, colours and magic numbers | Named constants and design tokens | Naming and constants |
| Cryptic names (`x`, `data`, `temp`, `res`) | Descriptive camelCase names that explain intent | Naming and constants |

## Project configuration and environments

- Before writing code, read the repository's actual configuration, and write for it:
  - `package.json` and the lockfile: the installed versions of TypeScript, React, Next.js, React Native, Node.js
    types, the test framework and every library you call.
  - `tsconfig*.json`, following every `extends`: the strict options, `lib`, `types`, `module`, `moduleResolution`,
    `jsx`, `paths`.
  - The ESLint configuration (`eslint.config.*` and every file it imports) and its per-file `files` blocks.
  - The Prettier configuration (`.prettierrc*`, `.prettierignore`).
  - The framework configuration (`next.config.*`, `app.json`, `metro.config.*`, `babel.config.*`).
  - The runtime requirement (`engines`, `.nvmrc`), browser targets, native platform requirements.
  - The test configuration, the `Taskfile.yml` tasks, the commit hooks, and the repository's `AGENTS.md` or
    `CLAUDE.md` instructions.
  - The existing code beside the file you change: its conventions decide every choice this skill leaves open.
- Establish the installed version of every framework and library before using a version-dependent API, and use only
  APIs that version has. The reason: tutorials and training data mix versions, and an API from another version
  either fails to compile or behaves differently at run time. Read the library's documentation for that version
  through Context7, and its type declarations in `node_modules`.
- Know the checks the code is written for. A repository that receives the owner's canonical checks has:
  - Compiler: `strict` (including `strictNullChecks`, `noImplicitAny`, `useUnknownInCatchVariables`),
    `noUncheckedIndexedAccess`, `noUnusedLocals`, `noUnusedParameters`, `noFallthroughCasesInSwitch`,
    `noImplicitReturns`, `noImplicitOverride`, `forceConsistentCasingInFileNames`, `isolatedModules`. Each project
    extends one environment file: `tsconfig.env-browser.json` (DOM types, no Node types), `tsconfig.env-node.json`
    or `tsconfig.env-react-native.json`.
  - Linter: `@eslint/js` recommended on every JavaScript and TypeScript file; typescript-eslint `strictTypeChecked`
    and `stylisticTypeChecked` on every TypeScript file; the React Hooks plugin's recommended rules (the Rules of
    Hooks and the React Compiler rules) in web and mobile repositories; any rules the repository adds, such as
    `react-refresh/only-export-components`.
  - Formatter: Prettier with its defaults (80 columns, two-space indent, double quotes, semicolons, trailing commas
    wherever valid, parentheses around every arrow parameter).
  - The same checks run on each edit, at commit, and in the repository's `lint` task.
- Treat a warning as a finding. A check passes only when it reports nothing.
- Never weaken the configuration: never change a compiler option, a lint rule, a lint severity, a formatter option,
  an ignore list or a check's file scope to make code pass. The configuration is the owner's; the code adapts to it.
- Write each file for the environment it runs in, and only that one:
  - Browser: DOM and Web APIs. No Node.js modules, no `process` beyond what the framework inlines, no file system.
  - Server (Node.js, including Next.js Server Components, Route Handlers and Server Actions): Node.js and Web APIs.
    No `window`, `document`, `localStorage` or other browser globals.
  - Edge runtime (where the project uses one): Web APIs only. No Node.js built-in modules.
  - Native (React Native): React Native components and APIs. No DOM, no HTML elements, no browser storage or
    navigation, no CSS.
- Share code between web and mobile only when it uses nothing specific to either: types, schemas, pure functions and
  hooks that call only React. Keep platform code in platform modules.

## Implementation hygiene

- Write no unused code: no unused import, variable, parameter, function, type, class member, label or
  `@ts-expect-error` (`no-unused-vars`, `noUnusedLocals`, `noUnusedParameters`). Delete it; never rename it with a
  leading underscore to hide it. A parameter that precedes a used parameter is allowed, because the signature
  requires it.
- Never destructure a property only to discard it (`const { password, ...publicUser } = user;` reports `password`
  as unused). Build the object you need explicitly, or select the wanted keys.
- Never bind a caught error you do not use: write `catch {` with no binding (`caughtErrors`). A `catch` without a
  binding still handles the failure (Error handling).
- Write no speculative code: no option, parameter, branch, wrapper, abstraction, export or configuration that no
  current requirement uses (`software-engineering`).
- Write no unreachable code (`no-unreachable`), no assignment that is overwritten before it is read
  (`no-useless-assignment`), no `let` that is never assigned (`no-unassigned-vars`), and no expression statement that
  does nothing (`no-unused-expressions`).
- Return an expression directly. A variable declared only to be returned on the next line is redundant.

  Instead of:

  ```ts
  function invoiceTotal(invoices: readonly Invoice[]): number {
    const totalAmount = sumAmounts(invoices);
    return totalAmount;
  }
  ```

  Write:

  ```ts
  function invoiceTotal(invoices: readonly Invoice[]): number {
    return sumAmounts(invoices);
  }
  ```

- Write no empty function, callback, handler, block or constructor (`no-empty-function`, `no-empty`). A function
  exists to do something. Where your own API needs a hook point that callers may leave out, make the callback
  optional and call it with `?.()`. Never pass a do-nothing function to satisfy a signature. Two narrow exceptions,
  neither of which is an empty function: an `interface`, overload signature or `abstract` method declares a contract
  without a body; and an `abstract` class leaves its methods to subclasses.
- Write no placeholder: no `TODO` stub, no `throw new Error("Not implemented")`, no branch that returns a dummy
  value, no commented-out code. Finish the work or leave it out.
- Never catch an error only to throw the same error again (`no-useless-catch`).
- Never check for a condition the types and the program already rule out (`no-unnecessary-condition`). An impossible
  check misleads the reader about which values can occur. When a value can be absent, its type says so and the check
  is required.
- Never hide invalid state behind a permissive fallback (`?? []`, `?? ""`, a default branch that returns a neutral
  value) where absence means the program is wrong. Reject it at the boundary (Contracts and runtime validation) or
  throw. Use a fallback only where the requirement defines one.

## Style and documentation

- Write every file in Prettier's style so its check reports nothing: 80 columns, two-space indentation, double quotes
  in code and JSX attributes, semicolons, trailing commas wherever valid, parentheses around every arrow parameter.
  Apply any override the repository's Prettier configuration states.
- Give every exported function, component, hook, class, type and constant a TSDoc comment (`/** ... */`). Say what it
  does or holds, each `@param`, what it `@returns`, and each failure it `@throws`. Document return values and failure
  modes, because the signature shows the type but not the meaning.

  Instead of:

  ```ts
  /** Loads the profile. */
  export async function loadProfile(profileUrl: URL): Promise<StoredProfile> {
    const response = await fetch(profileUrl, {
      signal: AbortSignal.timeout(PROFILE_TIMEOUT_MS),
    });
    if (!response.ok) {
      throw new ProfileLoadError(response.status);
    }
    const body: unknown = await response.json();
    return storedProfileSchema.parse(body);
  }
  ```

  Write:

  ```ts
  /**
   * Load a user profile from the profile service.
   *
   * @param profileUrl - Location of the profile resource.
   * @returns The validated profile.
   * @throws {ProfileLoadError} When the service answers with an error status.
   * @throws {ZodError} When the response does not hold a valid profile.
   */
  export async function loadProfile(profileUrl: URL): Promise<StoredProfile> {
    const response = await fetch(profileUrl, {
      signal: AbortSignal.timeout(PROFILE_TIMEOUT_MS),
    });
    if (!response.ok) {
      throw new ProfileLoadError(response.status);
    }
    const body: unknown = await response.json();
    return storedProfileSchema.parse(body);
  }
  ```

- Write a comment only for the why the code cannot show, in one line. Never restate what the code does.
- Log through the project's established logger, never with `console` in application code. `console` is allowed only
  in a command-line script whose output is its interface.

## Naming and constants

- Name every variable, function and parameter in descriptive `camelCase` that explains its intent. Replace cryptic
  names such as `x`, `data`, `temp`, `res`, `val`, `obj`, `item` where a domain name exists, and abbreviations a
  reader must decode (`usr`, `cfg`, `btn`).

  Instead of:

  ```ts
  const data = findExpiredUserIds(users);
  ```

  Write:

  ```ts
  const expiredUserIds = findExpiredUserIds(users);
  ```

- Name types, interfaces, classes and React components in `PascalCase`, and a component's props interface
  `<Component>Props`. Name a custom hook `useSomething`. Name a boolean as a question (`isActive`, `hasAccess`,
  `canEdit`). Name an event handler prop `onSomething` and the function that handles it `handleSomething`.
- Define strings, numbers and paths that carry meaning as named constants at the top of the module, in
  `UPPER_SNAKE_CASE` when they are configuration (`MAX_UPLOAD_BYTES`, `PROFILE_TIMEOUT_MS`). Replace hardcoded
  strings, URLs, durations, limits and magic numbers in the body of the code with those names. A closed set of
  related values is an `as const` object or a union of literals (Types and strict type checking).
- Use the design system's tokens for every colour, spacing, size, radius, shadow, font and z-index value (CSS and
  visual styling). A hardcoded design value is a magic number.
- Never shadow a name from an outer scope, a global or a built-in. Give the inner value its own name. The canonical
  configuration reports only the shadowing of `undefined`, `NaN`, `Infinity` and `globalThis`
  (`no-shadow-restricted-names`); the rest is yours to enforce.
- Never reuse one name for different values in one scope. A `let` reassigned to mean something new is two variables.

## Structure and complexity

- **CRITICAL:** Write every function, method, callback, component and hook as clean, flat code with a Cognitive
  Complexity of less than 7. Nested, high-cognitive-load structures are forbidden. The rules that follow in this
  section achieve it. Cognitive Complexity counts how hard code is to follow: each `if`, `else if`, `else`, ternary,
  `switch`, loop, `catch`, `&&`/`||`/`??` sequence in a condition and jump adds to it, and nesting adds more for every
  level. It is not cyclomatic complexity, which counts paths and ignores nesting; a function can pass a cyclomatic
  limit and still fail this rule. No lint rule in the canonical configuration measures Cognitive Complexity, so you
  enforce it as you write.
- Count each callback and each nested function as its own function, and keep each under the limit. A callback does
  not hide the complexity of the code around it: the enclosing function still counts the nesting it creates.
- Write zero nested loops or conditions. Nesting depth is at most one level: no `if` inside a loop, no loop inside an
  `if`, no conditional inside a conditional, unless it is absolutely unavoidable. Extract the inner part into a named
  function.
- Keep control flow flat with guard clauses; they are mandatory. Handle edge cases, errors and empty states first and
  return or throw immediately, so the core logic stays at the top level of the function.

  Instead of:

  ```ts
  function averageScore(
    scores: readonly number[] | undefined,
  ): number | undefined {
    if (scores !== undefined) {
      if (scores.length > 0) {
        const scoreTotal = scores.reduce((sum, score) => sum + score, 0);
        return scoreTotal / scores.length;
      }
    }
    return undefined;
  }
  ```

  Write:

  ```ts
  function averageScore(
    scores: readonly number[] | undefined,
  ): number | undefined {
    if (scores === undefined || scores.length === 0) {
      return undefined;
    }
    const scoreTotal = scores.reduce((sum, score) => sum + score, 0);
    return scoreTotal / scores.length;
  }
  ```

- Eliminate `else` after a branch that returns or throws. Validate the condition at the start and leave immediately.
- Extract complex conditions. When a function checks several conditions together, move that evaluation into a small
  named function that says what it decides.

  Instead of:

  ```ts
  if ((user.isAdmin && user.isActive) || user.isOwner) {
    openSettings(user);
  }
  ```

  Write:

  ```ts
  function canOpenSettings(user: User): boolean {
    return (user.isAdmin && user.isActive) || user.isOwner;
  }

  if (canOpenSettings(user)) {
    openSettings(user);
  }
  ```

- Write no nested ternary (`a ? b : c ? d : e`). Use guard clauses, a lookup object over a closed union, or a
  `switch`.
- Keep JSX declarative. Compute every value the markup needs above the `return`, in named variables or helper
  components. JSX holds at most one simple condition per element (`{isOpen && <Panel />}` with a boolean, or one
  ternary between two elements). A branch with its own logic becomes its own component.
- A component returns early for its loading, empty and error states, after its hooks (React), and renders the main
  state at the top level.
- Split a function that does more than one thing. Extract a part that has its own reason to change, not an arbitrary
  slice: never create a helper only to lower a metric, with a name that does not say what it decides or computes.
- Write code that reads as if a Principal Engineer who puts readability and linear scanning first wrote it. Rewrite,
  before delivering it, any function that cannot be read from top to bottom without jumping back to track state.

## Language idioms

- Declare with `const`. Use `let` only for a variable that is reassigned (`prefer-const`). Never use `var`
  (`no-var`).
- Compare with `===` and `!==` only. Never rely on implicit coercion: convert explicitly with `Number(text)`,
  `String(value)`, or a parse that is validated.
- Use `??` for a default when `0`, `""` or `false` is a valid value (`prefer-nullish-coalescing`). `||` replaces
  every falsy value, not only `null` and `undefined`.

  Instead of:

  ```ts
  const pageSize = requestedPageSize || DEFAULT_PAGE_SIZE;
  ```

  Write:

  ```ts
  const pageSize = requestedPageSize ?? DEFAULT_PAGE_SIZE;
  ```

- Use `?.` for a value whose type allows absence (`prefer-optional-chain`). Never use it on a value whose type rules
  out absence, and never use it to skip past an absence that means the program is wrong (Implementation hygiene).
- Test a boolean directly. Never compare it with `true` or `false` (`no-unnecessary-boolean-literal-compare`), and
  never convert a value that is already of the target type (`no-unnecessary-type-conversion`, `no-extra-boolean-cast`).
- Test a value that may be `0`, `""` or `NaN` by what you mean (`=== undefined`, `.length === 0`,
  `Number.isNaN(value)`), never by truthiness, which discards valid values.
- Build strings with template literals (`` `Hello ${name}` ``), never with `+` (`restrict-plus-operands`). Interpolate
  only strings: convert a number, boolean or other value explicitly with `String(value)` or a formatter
  (`toFixed`, `Intl.NumberFormat`) (`restrict-template-expressions`). Never interpolate an object, `null` or
  `undefined`; it prints `[object Object]`, `"null"` or `"undefined"` (`no-base-to-string`). Never wrap a single
  string in a template literal (`no-unnecessary-template-expression`).
- Give an arrow function whose result is `void` a block body: `() => { close(); }`, never `() => close()`
  (`no-confusing-void-expression`). The reason: an expression body returns the call's result, which suggests the
  caller uses a value that does not exist. This includes every JSX event handler that calls a state setter.

  Instead of:

  ```tsx
  <button type="button" onClick={() => setIsOpen(false)}>
    Close
  </button>
  ```

  Write:

  ```tsx
  <button
    type="button"
    onClick={() => {
      setIsOpen(false);
    }}
  >
    Close
  </button>
  ```

- Never write a statement that uses `&&`, `||` or a ternary for its side effect (`no-unused-expressions`). Write an
  `if`.
- Use the array methods for transformation and search: `map`, `filter`, `find` (not `filter(...)[0]`,
  `prefer-find`), `some`, `every`, `includes` (not `indexOf(...) !== -1`, `prefer-includes`), `flatMap`, `reduce`
  with a typed initial value (`prefer-reduce-type-parameter`). Use `for...of` where the loop needs `break`, `continue`
  or a sequential `await`, and never an index loop where `for...of` serves (`prefer-for-of`). Never use `for...in` on
  an array (`no-for-in-array`).

  Instead of:

  ```ts
  const userEmails: string[] = [];
  for (let index = 0; index < users.length; index++) {
    userEmails.push(users[index].email);
  }
  ```

  Write:

  ```ts
  const userEmails = users.map((user) => user.email);
  ```

- Never mutate an outer variable from inside `map`, `filter` or `reduce`. A transformation returns its result.
- Use `some`, `every`, `find` and `findIndex` in place of a manually maintained flag or counter.
- Use a `Set` for membership tests over a collection and a `Map` for a lookup table whose keys are not known at
  compile time. Use a `Record` only over a closed union of keys.
- Use `startsWith` and `endsWith` for prefix and suffix tests (`prefer-string-starts-ends-with`), and `RegExp#exec`
  for a single match (`prefer-regexp-exec`).
- Access a property with dot notation (`config.apiUrl`, `process.env.API_URL`), not a string literal index
  (`dot-notation`).
- Never `delete` a computed key (`no-dynamic-delete`). Use a `Map` and its `delete`, or build a new object without the
  key.
- Never spread a value whose spread loses its meaning: a string into an array, a promise, a function or a class
  instance into an object (`no-misused-spread`).
- Call a method through its object or bind it. Never pass a method as a detached reference
  (`unbound-method`): write `items.map((item) => formatter.format(item))`, not `items.map(formatter.format)`.
- Return a value on every path of a function that returns one (`noImplicitReturns`), and end every non-empty `case`
  with `break`, `return` or `throw` (`noFallthroughCasesInSwitch`). Wrap a `case` that declares a variable in braces
  (`no-case-declarations`).
- Mark every method that overrides a base method with `override` (`noImplicitOverride`).
- Never use `eval`, `new Function` or a string passed to `setTimeout` (`no-implied-eval`).

## Types and strict type checking

- **CRITICAL:** Never write `any`, in any position: not as an annotation, not in `as any`, not as a generic argument,
  not as `any[]` or `Record<string, any>` (`no-explicit-any`). Never let a value of type `any` flow into anything
  typed: assigning, calling, indexing, returning or passing an `any` is an error (`no-unsafe-assignment`,
  `no-unsafe-call`, `no-unsafe-member-access`, `no-unsafe-return`, `no-unsafe-argument`). The reason: one `any`
  switches the checker off for everything it touches, and the error it hides surfaces at run time.
- Type a value whose type is unknowable where it enters the program as `unknown`: parsed JSON, `fetch` and `Response`
  bodies, `localStorage` values, `postMessage` data, environment variables, form data, query parameters, message
  payloads, untyped third-party callbacks. Assign an API that returns `any` (`JSON.parse`, `response.json()`) to an
  `unknown` variable immediately, then narrow it with the project's schema library or a type guard before use
  (Contracts and runtime validation).

  Instead of:

  ```ts
  const order = JSON.parse(requestBody) as Order;
  ```

  Write:

  ```ts
  const parsedBody: unknown = JSON.parse(requestBody);
  const order = orderSchema.parse(parsedBody);
  ```

- Annotate every function parameter and declare the return type of every function, method, component and hook,
  including `void` and `Promise<void>`. The reason: the signature is the contract the reader reads; when the return
  type is inferred, a change in the body silently changes the contract for every caller. Annotations are for the
  reader; inference is for the checker.

  Instead of:

  ```ts
  function appendLogLine(logLines: string[], message: string) {
    logLines.push(message);
  }
  ```

  Write:

  ```ts
  function appendLogLine(logLines: string[], message: string): void {
    logLines.push(message);
  }
  ```

- Annotate a local variable whose type the reader cannot see in its initializer: an empty collection
  (`const names: string[] = [];`), `null` or `undefined` to be filled later, an `unknown` boundary value, a value
  narrower or wider than its initializer. Never annotate a local, parameter default or property initialized with a
  literal (`const retryLimit = 3;`, `(retries = 3) => ...`), because the literal already states the type
  (`no-inferrable-types`). Never repeat a type that is written in the initializer, as in a `new` expression
  (`consistent-generic-constructors`).
- Some constructs cannot take an annotation; let them take the type from context and keep the type exact at its
  source: a `for...of` variable (type the collection), a `catch` binding (always `unknown`), a destructured binding
  (annotate the whole pattern or its source), and an inline callback passed directly as an argument, such as a JSX
  event handler or an array method callback, which takes its parameter and return types from the callee's signature.
- Use the most specific type that is known: the domain interface, a union of literals, a branded identifier, the
  library's exported type. Never use a generic object type for a domain model: no `object`, `{}`
  (`no-empty-object-type`), `Record<string, unknown>`, `Function` (`no-unsafe-function-type`) or `Object`/`String`
  (`no-wrapper-object-types`) where the shape is known.
- Write an object type as an `interface` (`consistent-type-definitions`). Write unions, intersections, tuples, mapped
  types and function types as `type`. Write an array as `T[]` or `readonly T[]` (`array-type`), and a dictionary as
  `Record<Key, Value>` (`consistent-indexed-object-style`).
- Model a closed set of values as a union of string literals or an `as const` object with a type derived from it.
  Never use `enum`: a numeric enum accepts any number, and an enum emits run-time code that `isolatedModules` and
  type-only tooling handle badly.

  Instead of:

  ```ts
  enum DraftStatus {
    Draft,
    Sent,
  }
  ```

  Write:

  ```ts
  export const DRAFT_STATUSES = ["draft", "sent"] as const;
  export type DraftStatus = (typeof DRAFT_STATUSES)[number];
  ```

- Never use a type assertion (`as T`) to claim a type the code has not established
  (`consistent-type-assertions`, `no-unnecessary-type-assertion`). An assertion is a promise the checker cannot
  verify. Narrow instead: `typeof`, `instanceof`, `in`, a discriminant check, `Array.isArray`, a schema parse, or a
  type guard. Never write a double assertion (`as unknown as T`). Two forms are not claims and are allowed:
  `as const`, which makes a literal exact and read-only, and `satisfies T`, which checks a value against a type
  without changing its type.
- Never use the non-null assertion `value!` (`no-non-null-assertion`), and never use a definite-assignment assertion
  (`property!: T`) to hide an initialization problem. Check for absence and handle it; initialize the property in
  the constructor or make its type say it may be absent.
- Treat every indexed access as possibly absent: under `noUncheckedIndexedAccess`, `array[index]` and
  `record[key]` have the type `T | undefined`. Check the element before use, or use a form that cannot be out of
  range: `for...of`, `map`, `find` with a check, `Map.get` with a check, `at(-1)` with a check.

  Instead of:

  ```ts
  const firstName = users[0].name;
  ```

  Write:

  ```ts
  const firstUser = users[0];
  if (firstUser === undefined) {
    throw new Error("The team has no members");
  }
  const firstName = firstUser.name;
  ```

- Distinguish `null`, `undefined`, an absent property and an empty value in the types and in the code. Write an
  optional property as `name?: string` only when absent and present are the two states; write `name: string | null`
  when the producer always sends the key. Never treat `""`, `0` or `[]` as absent unless the contract says so.
- Model a value that is one of several shapes as a discriminated union with a literal `kind` field. Close every
  `switch` over it with a `never` check in the `default` branch, so adding a variant makes every unhandled `switch` a
  compile error.

  ```ts
  type PaymentEvent =
    | { readonly kind: "authorized"; readonly amountCents: number }
    | { readonly kind: "refunded"; readonly refundId: string };

  function describePaymentEvent(event: PaymentEvent): string {
    switch (event.kind) {
      case "authorized":
        return `Authorized ${String(event.amountCents)} cents`;
      case "refunded":
        return `Refund ${event.refundId}`;
      default: {
        const unhandledEvent: never = event;
        throw new Error(
          `Unhandled payment event: ${JSON.stringify(unhandledEvent)}`,
        );
      }
    }
  }
  ```

- Write a type predicate (`value is Order`) only when its body checks every property the type promises. A predicate
  that checks less is an unchecked assertion with a different spelling.
- Use `void` only as a return type or as the type argument of a promise or callback that returns nothing
  (`no-invalid-void-type`). Never write a union with a member another member already covers
  (`no-redundant-type-constituents`, `no-duplicate-type-constituents`).
- Never use a deprecated API, type or option (`no-deprecated`). Use the replacement the library's documentation for
  the installed version names.
- Use `JSX.Element` imported from React (`import type { JSX } from "react";`) or `ReactNode` as a component's return
  type, not the deprecated global `JSX` namespace.
- Type a JavaScript file (`.js`, `.jsx`, `.mjs`, `.cjs`) as TypeScript without the syntax. Start it with
  `// @ts-check` where the project type-checks JavaScript, and type every function, parameter, return value and
  object shape with JSDoc (`@param`, `@returns`, `@typedef`). Every rule in this skill applies to it. The reason: an
  untyped JavaScript function is an `any` at every call site.

  Instead of:

  ```js
  export function formatPrice(amountCents) {
    return `$${(amountCents / 100).toFixed(2)}`;
  }
  ```

  Write:

  ```js
  // @ts-check

  /**
   * Format an amount in cents as a dollar price.
   *
   * @param {number} amountCents - The amount in whole cents.
   * @returns {string} The price with a dollar sign and two decimals.
   */
  export function formatPrice(amountCents) {
    return `$${(amountCents / 100).toFixed(2)}`;
  }
  ```

- Fix every type error in the code. Never silence it (Tooling and completion checks).

## Generics and type relationships

- Use a generic when a function's input and output types are linked, so the relationship survives the call; `unknown`
  or a broad type would erase it.

  Instead of:

  ```ts
  function firstItem(items: readonly unknown[]): unknown {
    return items[0];
  }
  ```

  Write:

  ```ts
  function firstItem<Item>(items: readonly Item[]): Item | undefined {
    return items[0];
  }
  ```

- Use a type parameter only to relate two or more positions. A type parameter used once adds nothing
  (`no-unnecessary-type-parameters`). Constrain it as narrowly as the body needs (`<Key extends keyof Settings>`),
  never with a constraint that adds nothing (`no-unnecessary-type-constraint`).
- Never pass a type argument that equals the default (`no-unnecessary-type-arguments`), and never use a generic to
  let the caller claim a type the function cannot check, as in `parse<T>(text: string): T`. The parsing function
  takes a schema and returns the schema's type.
- Derive related types from one source instead of writing them twice: `Pick`, `Omit`, `Partial`, `ReturnType`,
  `Parameters`, `keyof typeof`, indexed access types, and the schema library's inferred type
  (`z.infer<typeof orderSchema>`).
- Carry a producer's known type through to its consumer. Never erase it with a broad signature, an `unknown`
  parameter that is then asserted, or a permissive adapter.
- Accept the widest read-only type a function needs (`readonly T[]`, `ReadonlyMap`, `Iterable<T>`, an interface of
  the members it reads) and return the narrowest concrete type.
- Describe an object a function accepts by the members it uses: an `interface` with only those members. Structural
  typing then accepts every object that has them.
- Merge overloads that differ only in one parameter type into one signature with a union (`unified-signatures`), and
  keep overloads of one name together (`adjacent-overload-signatures`).

## Contracts and runtime validation

- State each function's contract in its signature and TSDoc: inputs, outputs, absence as `T | undefined` or
  `T | null`, and failures as documented error types (Style and documentation).
- Types do not exist at run time. Validate data crossing a system boundary at that boundary, with the project's
  schema library (for example Zod's `schema.parse` or `safeParse`): HTTP requests and responses, Server Action and
  Route Handler arguments, form data, URL and query parameters, route parameters, cookies, headers, environment
  variables, `localStorage` and `AsyncStorage` values, `postMessage` data, WebSocket and GraphQL subscription
  messages, deep-link and navigation parameters, files, and third-party callbacks. Parse the data into a typed value
  before any internal code uses it.
- Validate environment variables once at start-up, in one module that exports a typed, validated configuration
  object. Never read `process.env` across the code base.
- Keep one schema as the single source of each boundary contract and derive the static type from it
  (`type Order = z.infer<typeof orderSchema>`). Never write the interface and the schema separately; they drift.
- Pass only validated, typed values to internal code, and never validate them again inside it. A value that came
  through a boundary parse, or was built by typed internal code, is trusted by its type. Validating it again is a
  redundant defensive check (Implementation hygiene).
- Enforce runtime preconditions that the type cannot express (a positive amount, a non-empty list, a range) at every
  exported function and every module boundary with an explicit `if (...) { throw new RangeError("...") }` carrying a
  descriptive message. Never use `console.assert` or a development-only assertion for them.
- Make illegal states unrepresentable: a union of literals over a free string, a discriminated union over several
  booleans that can contradict each other, a branded type over a bare `string` identifier, `readonly` over mutable.

  Instead of:

  ```ts
  interface RequestState {
    isLoading: boolean;
    hasError: boolean;
    profile?: Profile;
  }
  ```

  Write:

  ```ts
  type RequestState =
    | { readonly status: "loading" }
    | { readonly status: "failed"; readonly error: Error }
    | { readonly status: "loaded"; readonly profile: Profile };
  ```

- Share one exact contract between the producers and consumers you own: import the same schema and type on both
  sides. Reject drift instead of accepting either shape.
- Keep callers and callees consistent: when a signature changes, update every call site and the tests in the same
  change.
- Run the repository's code generation check when a schema, a GraphQL document or any other source of generated
  code changes, and commit the regenerated output (Tooling and completion checks).

## Error handling

- **CRITICAL:** Never swallow an error. Every caught error is handled: recovered from with a defined result, reported
  to the user, or rethrown with context. An empty `catch`, a `catch` that only logs and continues as if nothing
  happened, and a `.catch(() => undefined)` are forbidden.
- Catch only what you can handle at that point; let everything else propagate. Narrow the caught value, which is
  `unknown` (`useUnknownInCatchVariables`), before using it: `if (error instanceof ProfileNotFoundError)`. Rethrow
  every error the `catch` does not handle.
- Throw only `Error` objects or subclasses (`only-throw-error`), and reject promises only with them
  (`prefer-promise-reject-errors`). The reason: only an `Error` carries a stack trace and a type to narrow on.
- Preserve the original error as `cause` when throwing a new error from a `catch`, and name the operation that failed
  (`preserve-caught-error`).

  Instead of:

  ```ts
  try {
    await saveDraft(draft);
  } catch {
    throw new Error("Save failed");
  }
  ```

  Write:

  ```ts
  try {
    await saveDraft(draft);
  } catch (error) {
    throw new Error(`Saving draft ${draft.id} failed`, { cause: error });
  }
  ```

- Type the parameter of a promise `.catch` callback as `unknown` (`use-unknown-in-catch-callback-variable`).
- Define an `Error` subclass, with its own `name` and the fields a caller needs, for each failure a caller is expected
  to handle differently. Use the built-in `TypeError` and `RangeError` for precondition failures.
- Log an error once, where it is handled, never at every layer it passes through. Never log an error and rethrow it.
- Show a failure to the user where the user can act on it: an error state with a retry, a form field message, an
  error boundary fallback (React). A request with no error state leaves the user waiting forever.
- Never put sensitive data (credentials, tokens, personal data) into an error message or a log (Security and
  privacy).

## Async and concurrency

- Await, return, or explicitly handle every promise (`no-floating-promises`). A promise nobody waits for loses its
  rejection, so the failure is never seen, and the work may not have finished when the caller continues. Where
  nothing can await (an event handler, a module start-up, a callback a library calls), attach a `.catch` whose
  handler reports the failure. Never use `void` to discard a promise; it hides the failure.

  Instead of:

  ```ts
  void refreshDashboard();
  ```

  Write:

  ```ts
  refreshDashboard().catch(reportBackgroundFailure);
  ```

- Never pass an async function where a function returning `void` is expected: a JSX event handler, an
  `addEventListener` listener, `Array#forEach`, a `setTimeout` callback (`no-misused-promises`). Write a synchronous
  function that starts the work and handles its failure, use `for...of` with `await` for sequential work, or
  `Promise.all` with `map` for concurrent work.

  Instead of:

  ```tsx
  <button
    type="button"
    onClick={async () => {
      await saveDraft(draft);
    }}
  >
    Save
  </button>
  ```

  Write:

  ```tsx
  <button
    type="button"
    onClick={() => {
      saveDraft(draft).catch(showSaveFailure);
    }}
  >
    Save
  </button>
  ```

- Never write an `async` Promise executor (`no-async-promise-executor`), and never wrap an existing promise in
  `new Promise`. Use `new Promise` only to adapt a callback-based API that has no promise form.
- Never mark a function `async` when it does not `await` (`require-await`), and never `await` a value that is not a
  promise (`await-thenable`).
- Inside a `try` block, write `return await promise`, so a rejection is caught by that `try` and its `finally` runs
  after the work ends (`return-await`). Elsewhere, return the promise without `await`.
- Run independent operations concurrently with `Promise.all`, or `Promise.allSettled` when each failure is handled on
  its own.

  Instead of:

  ```ts
  const profile = await loadProfile(userId);
  const preferences = await loadPreferences(userId);
  ```

  Write:

  ```ts
  const [profile, preferences] = await Promise.all([
    loadProfile(userId),
    loadPreferences(userId),
  ]);
  ```

- Run operations sequentially, with `await` in a `for...of` loop, when each depends on the one before, when order is
  part of the requirement, or when a rate limit or a shared resource allows one at a time. Name the reason in the
  function's name or TSDoc, so the next reader does not "fix" it into `Promise.all`.
- Bound concurrency over a collection of unknown size: process it in batches of a named size, or through the
  project's limiter, never with one `Promise.all` over every element.
- Give every network call a timeout (`AbortSignal.timeout(TIMEOUT_MS)`), and pass an `AbortSignal` through long or
  cancellable work. Combine the caller's signal with a timeout with `AbortSignal.any` where the runtime has it.
- Guard against stale results: when a newer request supersedes an older one (a search as the user types, a route
  change), abort the older one, and ignore a result that arrives after its request was superseded.
- Give every background operation an owner who awaits it or handles its failure, and stops it when its owner ends
  (Resource lifecycle).
- Keep synchronous code synchronous. Making a function `async` without a reason adds a promise every caller must
  handle.

## Modules and dependency boundaries

- Write ES modules: `import` and `export`. Never use `require`, `module.exports` or `exports` in new code
  (`no-require-imports`). Edit an existing CommonJS file in its own module system, and never mix the two in one
  file. In an ES module, use `import.meta.url` and `import.meta.dirname` where the runtime has them, never
  `__dirname` or `__filename`.
- Import a type with `import type`, and re-export a type with `export type` (`isolatedModules`), so the import
  disappears from the emitted JavaScript.
- Write import specifiers as the project's module resolution requires: no extension under `"bundler"` resolution,
  the `.js` extension of the emitted file under `"NodeNext"`, and the project's path aliases (`@/...`) where they are
  configured. Match the case of every path exactly (`forceConsistentCasingInFileNames`).
- Prefer named exports, so a name is the same at every import site. Use a default export only where the framework
  requires one: a Next.js `page`, `layout`, `loading`, `error`, `not-found` or `route` file's component, a
  configuration file, an Expo Router screen.
- Make a module that exports a React component export only components, plus names the repository's
  `react-refresh/only-export-components` configuration allows (such as Next.js `metadata`, `generateMetadata`,
  `dynamic`). Move constants, hooks, helpers and types that other modules import into their own modules. The reason:
  fast refresh can only preserve state for a module that exports only components.
- Import only what a package publicly exports: its `exports` map in `package.json` and its type declarations. Never
  import from a package's internal paths (`dist/...`, `lib/...`, `src/...`). Before using a function, component,
  option or configuration property of a library, confirm it exists in the installed version's type declarations or
  documentation. Never invent an API that looks plausible.
- Before adding a dependency, check whether the platform, the standard library or an installed dependency already
  does the job (`software-engineering`). Add a dependency only when none does, at a version compatible with the
  installed framework and runtime, and check its bundle cost for client code (Performance).
- Keep one concern per module and keep modules small enough to read whole. Never create a circular import.
- Keep the direction of dependencies one way: UI depends on domain logic, domain logic depends on nothing that
  renders. Never import server-only code into client code or platform code into shared code (Project configuration
  and environments).

## Software design

- Follow DRY: state each piece of logic or knowledge once, and have every other place import it. A schema, a type,
  a constant and a design token each have one home.
- Follow YAGNI: build what the current requirement needs, and add a capability when a real requirement calls for it.
- Follow KISS: choose the simplest design that meets the requirement, readable without explanation.
- Prefer composition over inheritance: give a function or a component the collaborators it needs as parameters or
  props, and describe shared behaviour with an interface. Write a class only where state and behaviour belong
  together, never a class with only static members (`no-extraneous-class`).
- Write no mutable module-level state. Pass state explicitly, as parameters and return values, props, or React state
  and context. A module may hold:
  - immutable constants: primitives, `as const` literals, frozen tables, compiled regular expressions without the
    `g` or `y` flag, schemas;
  - on a server, long-lived clients created once at module load and never changed per request (an SDK client, a
    database pool, a logger), because the runtime reuses them across requests.
  Never keep per-request or per-user data in module scope on a server: one server process serves many users at once
  (Next.js).
- Inject a dependency that has side effects (a clock, a random source, a network client) where the code must be
  tested or reused with another one, rather than reaching for a global.
- Expose a property through a `get` accessor rather than a `getValue()` method, and pair a getter and a setter with
  the same type (`related-getter-setter-pairs`).

## Resource lifecycle

- Release every resource you acquire on every path: a listener, a timer, an interval, a subscription, a socket, a
  stream, a file handle, an `AbortController`, an observer. Acquire it, then release it in a `finally` block or a
  cleanup function, so a failure does not leak it.
- Release in `finally` without hiding the original failure: never `return` or `throw` from a `finally` block
  (`no-unsafe-finally`). When releasing can fail, report that failure without replacing the original one.

  Instead of:

  ```ts
  const connection = await openConnection(endpoint);
  const result = await connection.query(statement);
  await connection.close();
  return result;
  ```

  Write:

  ```ts
  const connection = await openConnection(endpoint);
  try {
    return await connection.query(statement);
  } finally {
    await connection.close();
  }
  ```

- Return a cleanup function from every React effect that acquires something, and make it release exactly that
  (React).
- Cancel work its owner no longer needs: abort the request with its `AbortController`, clear the timer, unsubscribe.
  Distinguish a cancellation you triggered from a failure: check `signal.aborted` before treating an `AbortError` as
  expected, and handle every other error.
- Stop a component's or a screen's background work when it unmounts, and an application's when its process or app
  state ends (React Native, Node.js).

## State ownership and mutation

- Never mutate a parameter, a caller-owned object, React props, React state, context values, or values passed to a
  hook or to JSX. Return a new value instead (`[...items, newItem]`, `{ ...draft, title }`, `items.filter(...)`,
  `toSorted`, `toReversed`, `with` where the target supports them).

  Instead of:

  ```ts
  function addTag(post: Post, tag: string): Post {
    post.tags.push(tag);
    return post;
  }
  ```

  Write:

  ```ts
  function addTag(post: Post, tag: string): Post {
    return { ...post, tags: [...post.tags, tag] };
  }
  ```

- Mutate only what the current function created and still owns, such as a local array it builds and then returns.
  One narrow exception: a function whose purpose is to fill a collection its caller passes, such as an accumulator,
  takes a mutable parameter type, says so in its name and TSDoc, and mutates nothing else.
- Mark data that must not change as `readonly`: `readonly` properties, `readonly T[]`, `ReadonlyMap`,
  `ReadonlySet`, `as const` tables. `readonly` is a compile-time check only. Where an object must not change at run
  time, such as a shared configuration table, freeze it with `Object.freeze`, which is shallow.
- Copy deeply when nested data changes: a spread copies one level only. Copy each level you change, or use
  `structuredClone` for plain data that has no functions or class instances.
- Give every piece of state one owner. Never keep the same data in two places that must be kept in step: local state
  copied from server data, a prop copied into state, a value stored and also derivable. Derive it instead.

## React

These rules apply to every React component and hook, on the web and on mobile. Establish the React version first:
APIs such as `use`, `useActionState`, `useEffectEvent`, `ref` as a prop, and the React Compiler belong to particular
versions.

### Rules of Hooks

- Call hooks only at the top level of a function component or a custom hook, never inside a condition, a loop, a
  nested function, a `try`/`catch`, or after an early return (`rules-of-hooks`). The reason: React identifies each
  hook by its call order, so a hook skipped on one render attaches state to the wrong hook on the next.
- Guard clauses and the Rules of Hooks fit together in one order: call every hook first, then write the guard
  clauses that return early, then the main render. A guard that needs a hook's result follows that hook; a hook never
  follows a guard. When a hook should run only in one state, pass it a disabling option, or move the hook into a
  child component that renders only in that state.

  Instead of:

  ```tsx
  function ProfilePanel({ userId }: ProfilePanelProps): JSX.Element {
    if (userId === undefined) {
      return <SignInPrompt />;
    }
    const [isEditing, setIsEditing] = useState(false);
    return <ProfileEditor isEditing={isEditing} onEditingChange={setIsEditing} />;
  }
  ```

  Write:

  ```tsx
  function ProfilePanel({ userId }: ProfilePanelProps): JSX.Element {
    const [isEditing, setIsEditing] = useState(false);
    if (userId === undefined) {
      return <SignInPrompt />;
    }
    return <ProfileEditor isEditing={isEditing} onEditingChange={setIsEditing} />;
  }
  ```

- Name every custom hook `useSomething`. A function that calls a hook is a hook and takes the prefix; a function that
  calls no hook never takes it.

### Pure render

- Keep render pure: the same props, state and context always produce the same output, and rendering changes nothing
  outside the component (`purity`, `globals`). Never call the network, start a timer, call `Math.random()`,
  `Date.now()` or `new Date()`, log, or write to a variable outside the component during render. The reason: React
  renders a component as often as it needs to (twice in development Strict Mode), so a side effect in render runs an
  unpredictable number of times.
- Never read or write `ref.current` during render (`refs`). A ref holds a value that does not affect the output (a DOM
  node, a timer id, an `AbortController`); read and write it in event handlers and effects. A value that affects the
  output is state.
- Never call a state setter unconditionally during render (`set-state-in-render`); it renders again without end.
- Never wrap rendering in `try`/`catch` to catch a child's render error (`error-boundaries`); render errors are
  caught by an error boundary.
- Return a value from every `useMemo` callback and cause no side effect in it (`use-memo`).

### Effects

- Use an effect only to synchronise with a system outside React: a subscription, a browser or device API, a non-React
  widget, a connection, a timer. Never use an effect to compute a value from props or state, or to respond to a user
  action. The reason: an effect runs after the screen updates, so computing in it renders once with stale data first.
  A derived value is computed during render; work caused by a user action belongs in that action's event handler.

  Instead of:

  ```tsx
  const [visibleTodos, setVisibleTodos] = useState<Todo[]>([]);
  useEffect(() => {
    setVisibleTodos(todos.filter((todo) => !todo.isDone));
  }, [todos]);
  ```

  Write:

  ```tsx
  const visibleTodos = todos.filter((todo) => !todo.isDone);
  ```

- Never set state synchronously in an effect's body to mirror other state (`set-state-in-effect`). Compute the value
  during render, or reset a component's state by giving it a different `key`.
- List every reactive value the effect reads (props, state, and anything declared in the component body) in its
  dependency array (`exhaustive-deps`). When a dependency makes the effect run too often, change the code, never the
  array: move an object or function the effect needs inside the effect, move a value that never changes outside the
  component, or, where the installed React version has it, read the latest value through `useEffectEvent`. A missing
  dependency is a stale-data bug.
- Return a cleanup function from every effect that subscribes, starts a timer, opens a connection, adds a listener or
  starts a request, and make it undo exactly that. The reason: the effect runs again whenever its dependencies change,
  and Strict Mode mounts every component twice in development; without cleanup each run leaves the previous one
  running.
- An effect callback cannot be `async`. Start the async work inside it with its failure handled, abort it in the
  cleanup, and ignore a result that arrives after cleanup. Each callback, the effect and its cleanup, counts as its
  own function for Cognitive Complexity (Structure and complexity): extract the async work into a named function.

  ```tsx
  useEffect(() => {
    const controller = new AbortController();
    loadSuggestions(query, controller.signal)
      .then(setSuggestions)
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setLoadError(toError(error));
        }
      });
    return () => {
      controller.abort();
    };
  }, [query]);
  ```

- Prefer the project's data layer (the framework's server data loading, or the query library the project uses) over
  fetching in an effect. The data layer handles caching, deduplication, cancellation and races that an effect-based
  fetch must otherwise handle itself.

### State

- Keep state minimal: store only what cannot be computed from props, other state or server data. Two pieces of state
  that must always agree are one piece of state.
- Never copy a prop into state to keep it in step with the prop. Use the prop directly, or name the prop
  `initialSomething` when it is only a starting value.
- Use the functional update form (`setCount((count) => count + 1)`) when the next state depends on the previous one,
  and only then.
- Keep state as close as possible to where it is used. Lift it to the nearest common parent only when two components
  need it. Use context for values many distant components need and that change rarely (the signed-in user, the
  theme, the locale). Never move state into a global store only to avoid passing props through two levels.
- Keep server data in the data layer's cache, not in duplicated local state.
- Render every state of every asynchronous operation: loading, empty, failed (with a way to retry where retrying can
  succeed) and loaded.

### Identity, keys and memoization

- Define every component at module level, never inside another component's body (`static-components`). A component
  defined during render is a new type on every render, so React unmounts and remounts it, losing its state and focus.
- Give every element of a rendered list a `key` that is stable and unique among its siblings, taken from the data (an
  id). Never use the array index when the list can be reordered, filtered or inserted into, and never a random value.
  The reason: React matches elements across renders by key; an unstable key attaches one item's state to another or
  remounts every item.
- Optimise from evidence. Add `useMemo`, `useCallback` or `memo` only where a measurement shows a cost, or where an
  API requires a stable identity (a dependency of another hook, a prop of a memoized child). Where the project uses
  the React Compiler, write no manual memoization; the compiler adds it. When you do memoize, list exactly the
  dependencies the callback reads (`preserve-manual-memoization`).
- Use a library API that is compatible with memoization where the library offers one, such as React Hook Form's
  `useWatch` in place of `watch` (`incompatible-library`).

### Errors and obsolete patterns

- Wrap each independently failing region of a page in an error boundary, so a failure in one widget shows a fallback
  for that widget instead of a blank page. On the web, use the framework's error files where it has them (Next.js).
- Write function components only. Never write a class component, a lifecycle method (`componentWillMount`,
  `componentDidUpdate`), `defaultProps` on a function component, string refs or `findDOMNode`. An error boundary is the
  one place a class is still required, where the project has no error boundary component or library.
- Never assume Strict Mode or the React Compiler is off: write code that is correct when every component renders and
  every effect runs twice in development.

## Component and hook design

- Give each component one purpose. Extract a part that has its own state, its own data or its own reason to change.
  A component whose render function needs scrolling to read is several components.
- Type props with an `interface` named `<Component>Props` whose properties are `readonly`. Destructure props in the
  parameter list. Type `children` as `ReactNode`.
- Type events and refs with React's types: `ChangeEvent<HTMLInputElement>`, `FormEvent<HTMLFormElement>`,
  `MouseEvent<HTMLButtonElement>`, `useRef<HTMLDivElement>(null)`. Type state whose initial value does not show its
  type (`useState<Profile | null>(null)`).
- Pass data down through props and events up through callbacks. A callback prop's name says what happened
  (`onSelect`, `onSubmit`), not what the parent will do.
- Compose with `children` and small components before adding configuration props. A component with many boolean
  props that switch its behaviour is several components.
- Make a form input either controlled (`value` and `onChange`) or uncontrolled (`defaultValue`), never both and never
  switching between them.
- Put reusable stateful logic in a custom hook that returns a typed object or tuple, and keep the hook free of
  markup. Keep a hook's own Cognitive Complexity under 7 like any function.
- Compose every page from the project's design system components when it has one, and load its skill or
  documentation before writing UI.

## Next.js

These rules apply to code in a Next.js application. Establish the Next.js version and whether the code is in the App
Router (`app/`) or the Pages Router (`pages/`) first, and follow that router's conventions only. Never mix the two in
one route, and never follow a tutorial for the other router or another major version.

### Server and Client Components

- Leave every component a Server Component unless it needs state, effects, event handlers, or a browser API. Add
  `"use client"` only to the module at the boundary where interactivity begins, as low in the tree as possible. The
  reason: everything a Client Component imports is sent to the browser as JavaScript.
- A Client Component is also rendered on the server for the first page load. Never read `window`, `document`,
  `localStorage` or another browser API during its render; read them in an effect or an event handler.
- Render the same output on the server and on the first client render, so hydration matches: no `Date.now()`,
  `Math.random()`, locale-dependent formatting without a fixed locale and time zone, or `typeof window` branch in
  render.
- Pass only serializable props from a Server Component to a Client Component: plain objects, arrays, strings,
  numbers, booleans, `null`, `Date` and the other values the installed version documents. Never pass a function
  (other than a Server Action), a class instance or a value with secrets.
- Import `server-only` at the top of every module that holds secrets, database access or server-side logic, so
  importing it into client code fails the build.
- Fetch data in the Server Component that needs it, directly from its source (the database, the service). Never call
  the application's own Route Handlers over HTTP from a Server Component.
- Start independent server fetches together (`Promise.all`), and stream slow parts with `Suspense` and the route's
  `loading` file, instead of fetching one after another.

### Server Actions and Route Handlers

- Treat every Server Action (`"use server"`) and every Route Handler as a public endpoint that anyone can call with
  any arguments. In each one, authenticate the caller, authorize the specific action on the specific resource, and
  validate every argument with a schema, before doing anything. A check in the page or the client is not a control.

  Instead of:

  ```ts
  "use server";

  export async function deleteNote(noteId: string): Promise<void> {
    await notes.delete(noteId);
  }
  ```

  Write:

  ```ts
  "use server";

  export async function deleteNote(noteId: unknown): Promise<void> {
    const session = await requireSession();
    const validNoteId = noteIdSchema.parse(noteId);
    await assertCanEditNote(session.userId, validNoteId);
    await notes.delete(validNoteId);
    revalidatePath(NOTES_PATH);
  }
  ```

- Use a Server Action for a mutation the application's own UI performs, and a Route Handler for an endpoint another
  client calls (a webhook, a mobile app, a third party).
- Return a typed, serializable result from a Server Action for an expected failure the UI shows (a validation
  message). Throw for an unexpected failure.
- Revalidate or refresh the data a mutation changes (`revalidatePath`, `revalidateTag`, `router.refresh()`), so the
  page does not show stale data after it.

### Caching, rendering and configuration

- Establish the installed version's caching defaults for `fetch`, Route Handlers and the router cache before relying
  on caching, and state the caching you need explicitly. Never cache a response that holds user-specific data under a
  key that other users share.
- Know which parts of a route render at build time, at request time, or stream, and never assume a request-time
  value (cookies, headers, search parameters) is available at build time. Follow the installed version's API for
  request data: in Next.js 15, `cookies()`, `headers()`, `params` and `searchParams` are asynchronous.
- Read server-only configuration from environment variables without the public prefix. Only variables prefixed
  `NEXT_PUBLIC_` reach the browser, and they are inlined at build time: changing one needs a new build. Never put a
  secret in a `NEXT_PUBLIC_` variable.
- Use the framework's components where they exist: `next/link` for internal navigation, `next/image` for images,
  `next/font` for fonts, the `metadata` export or `generateMetadata` for the document head.
- Use only the APIs the route's runtime supports (Node.js or edge), and only the features the deployment target
  supports.

## React Native

These rules apply to code in a React Native application. Establish the React Native version, whether the project
uses Expo, and which navigation, storage and list libraries it uses first.

- Render only React Native components: `View`, `Text`, `Pressable`, `Image`, `TextInput`, `ScrollView`, the list
  components, and the project's design system components. Never render an HTML element or use a DOM API. Put every
  string inside a `Text`.
- Style with `StyleSheet.create` or the project's styling system, using only style properties React Native supports.
  There are no CSS files, selectors, cascade or units other than density-independent numbers. Take values from the
  design system's tokens.
- Use `Pressable` for touch targets, and give every interactive element an accessibility role and label (`role` or
  `accessibilityRole`, `accessibilityLabel` or text content) and its state (Accessibility).
- Render a long or unbounded list with a virtualized list (`FlatList`, `SectionList`, or the project's list library),
  never with `ScrollView` and `map`. Give it a stable `keyExtractor`, keep `renderItem` light, and provide
  `getItemLayout` when items have a fixed size. Never disable virtualization.
- Keep expensive work off the JavaScript thread during interaction: no heavy computation in render, in `renderItem`
  or in a gesture handler. Run animations on the native driver or the project's animation library's UI thread.
- Respect the device: handle safe areas with `react-native-safe-area-context` (the built-in `SafeAreaView` is
  deprecated), the keyboard with `KeyboardAvoidingView` or the project's keyboard library, orientation changes, and
  the user's font scale. Never fix a text container's height.
- Store credentials and tokens only in the platform's secure storage (the iOS Keychain and Android Keystore, through
  the project's secure storage library). Never store them in `AsyncStorage`, which is unencrypted.
- Validate every deep link and navigation parameter with a schema before use, and never let a link trigger a
  sensitive action without the user's confirmation.
- Request a permission at the moment the feature needs it, handle denial, and never assume a permission granted once
  stays granted.
- Remove every listener, subscription and timer when its screen unmounts (`AppState`, `Linking`, `Keyboard`,
  `Dimensions` listeners included). Never assume JavaScript keeps running in the background; use the platform's
  background APIs where the requirement needs background work.
- Branch on platform only where the platforms truly differ, with `Platform.OS` or `Platform.select`, or with
  platform-specific files (`.ios.tsx`, `.android.tsx`) for larger differences.
- Use a native module only in a version that supports the installed React Native version and its architecture.

## Node.js

These rules apply to Node.js scripts, servers and tooling. Establish the Node.js version the project runs on first.

- Import built-in modules with the `node:` prefix (`import { readFile } from "node:fs/promises";`).
- Use the promise-based APIs (`node:fs/promises`, `node:timers/promises`, `node:stream/promises`). Never call a
  synchronous file or process API (`readFileSync`, `execSync`) in a request path or on a hot path; a synchronous call
  blocks every request the process serves. A command-line script may use them where its output depends on them in
  order.
- Run a child process with `execFile` or `spawn` and an argument array, never with `exec` and a command string built
  from input. The reason: a command string is parsed by a shell, so input in it is shell injection.
- Process large data as a stream with `pipeline`, never by reading it whole into memory.
- Validate `process.env` once at start-up into a typed configuration (Contracts and runtime validation), and fail at
  start-up when a required variable is missing.
- Exit a command-line script with a non-zero code on failure, after reporting the failure on stderr. Never let a
  rejected promise end the process without a report.
- Shut a server down gracefully: on the termination signal, stop accepting work, finish or abort what is in flight
  within a bound, and release resources (Resource lifecycle).

## HTML

- Use the native element for its purpose: `<button>` for actions, `<a href>` for navigation, `<form>` with a submit
  handler for forms, `<label>` for labels, headings for headings, lists for lists, `<table>` for tabular data, and the
  landmarks `<header>`, `<nav>`, `<main>`, `<footer>`. The reason: native elements bring keyboard handling, focus and
  the right screen reader role; a `<div>` with a click handler brings none of them.

  Instead of:

  ```tsx
  <div className="save-button" onClick={handleSave}>
    Save
  </div>
  ```

  Write:

  ```tsx
  <button type="button" className="save-button" onClick={handleSave}>
    Save
  </button>
  ```

- Give every `<button>` an explicit `type` (`button`, `submit` or `reset`). A button inside a form without one
  submits the form.
- Order headings without skipping levels, with one `<h1>` per page.
- Write valid nesting: no interactive element inside another (a button inside a link), no block element inside an
  inline-only element, no `<div>` directly inside a `<ul>`.
- Add no wrapper element that has no layout, semantic or styling purpose. Use a fragment in React.
- Set the document's `lang` attribute and a unique, descriptive `<title>` per page.
- Give every external link that opens a new tab `rel="noopener noreferrer"`.

## CSS and visual styling

- Use the styling approach the project already uses (CSS Modules, utility classes, a CSS-in-JS library, a design
  system). Never add a second one.
- Take every colour, spacing, size, radius, shadow, font, breakpoint, duration and z-index from the design system's
  tokens or theme. Never hardcode a design value. The reason: the design system carries the decided look and the
  accessibility work (contrast, focus styles, target sizes) done once; a hand-made value drifts from both.
- Keep specificity low and flat: style through classes, never through IDs or long descendant selectors. Never use
  `!important` except to override third-party styles you cannot reach any other way.
- Use z-index values only from the token scale, never an arbitrary number.
- Lay out with flexbox and grid, in relative units (`rem`, `%`, `fr`), with content that reflows from a 320 CSS pixel
  wide viewport to a wide desktop. Never fix a width or height on text containers, and never position with absolute
  pixel values what flow layout can place. Never compute in JavaScript a layout CSS can express.
- Never remove the focus indicator. Style it with `:focus-visible` with at least the visibility of the default
  (Accessibility).
- Honour `prefers-reduced-motion`: reduce or remove non-essential animation for users who ask for it.
- Never convey information by colour alone, and meet the contrast ratios (Accessibility).

## Accessibility

Accessibility is part of correctness: a control that cannot be reached by keyboard or announced by a screen reader is
a broken control. Write to WCAG 2.2 level AA. The linters check almost none of this, so it is written in, not waited
for.

- Give every form control a visible label tied to it (`<label htmlFor>` or wrapping), and connect help text and error
  messages with `aria-describedby`. A placeholder is not a label; it disappears on input.
- Give every meaningful image a text alternative that says what it conveys, and every decorative image `alt=""`. Give
  an icon-only button an accessible name.
- Make everything usable with the keyboard alone, in a logical order, with no keyboard trap. Never put a positive
  `tabIndex` on anything.
- Keep the focus indicator visible, and never hidden behind sticky headers or overlays.
- Manage focus on a change of context: move focus into a dialog when it opens, keep it there while it is open, and
  return it to the control that opened it when it closes. Use the native `<dialog>` or the design system's dialog,
  which do this.
- Meet contrast: 4.5:1 for normal text, 3:1 for large text and for the boundaries of controls and focus indicators.
- Make pointer targets at least 24 by 24 CSS pixels. On mobile, follow the platform guidance of 44 by 44 points on
  iOS and 48 by 48 density-independent pixels on Android.
- Announce the result of an asynchronous action that does not move focus (saved, failed, three results found)
  through a live region (`role="status"`, or `role="alert"` for errors).
- Use ARIA only where no native element expresses the role, and then follow the WAI-ARIA Authoring Practices pattern
  for that widget completely: roles, states, properties and keyboard behaviour. Never add ARIA that repeats what the
  native element already says; wrong ARIA is worse than none.
- Allow zoom to 200 percent without loss of content, and never disable zoom (`user-scalable=no`).
- In React Native, give every interactive element a role and a label, expose its state (selected, disabled,
  checked, expanded), group related elements into one accessible element where they read as one, and support the
  screen reader's actions for custom controls.
- Verify each page against this section before it is finished. The audit procedure is in the `a11y-audit` skill, or
  in the project's own accessibility audit where it has one.

## Security and privacy

- Render untrusted content as text: put it in JSX children or attributes, which React escapes. Never pass fetched,
  stored or user-supplied content to `dangerouslySetInnerHTML` or `innerHTML`. Where HTML from outside must be
  rendered, sanitize it with the project's maintained sanitizer (for example DOMPurify) immediately before rendering.
- Validate every URL that comes from data before putting it in `href`, `src`, `window.location`, `router.push` or a
  redirect: parse it with `new URL`, and allow only `https:` (and `mailto:`, `tel:` or same-origin relative paths
  where the requirement needs them). Redirect only to same-origin paths or an allow-list of hosts, so the application
  cannot be used as an open redirect.
- Enforce authentication and authorization on the server for every operation and every piece of data (Next.js). A
  check in client code, a hidden button or a disabled route is a convenience, never a control.
- Validate every input on the server, whatever the client validated (Contracts and runtime validation).
- Build database queries, GraphQL operations, shell commands and file paths from input only through parameters,
  variables, argument arrays and path checks that keep the result inside its root, never by string concatenation.
- Never put a secret in client code, in any build-time variable the bundler inlines into client code (such as
  `NEXT_PUBLIC_*` or `EXPO_PUBLIC_*`), in the repository or in a log: everything in a bundle is readable by anyone.
  Secrets stay on the server.
- Keep session tokens in `HttpOnly`, `Secure`, `SameSite` cookies on the web where the architecture allows, and in
  secure storage on mobile. Never keep a long-lived credential in `localStorage` or `AsyncStorage`.
- Check `event.origin` against an allow-list before using a `postMessage` message.
- Write no inline script and no inline event handler string, so the page works under a strict Content Security
  Policy.
- Never log credentials, tokens, full request bodies or personal data. Log identifiers and outcomes.
- Never turn a security control off for convenience: no disabled certificate checks, no `*` CORS origin on a
  credentialed endpoint, no skipped CSRF protection, no relaxed Content Security Policy.

## Performance

- Optimise from evidence: a measurement (the React Profiler, Lighthouse, Core Web Vitals, a trace) shows the cost
  before you change code for speed. Correctness and readability come first.
- Send less JavaScript: keep components on the server where the framework allows (Next.js), split code by route, load
  a rarely used heavy component lazily (`next/dynamic`, `lazy` with `Suspense`), and check a dependency's bundle cost
  before adding it to client code.
- Avoid request waterfalls: start independent requests together, and fetch data where it is needed on the server
  rather than in chains of client effects.
- Give every image its dimensions or an aspect ratio, and serve it at the size and in the format its slot needs, so
  the layout does not shift and the page downloads no more than it shows.
- Virtualise a list that can hold hundreds of rows, on the web and on mobile.
- Keep work out of render that does not need to be there, and debounce or throttle work driven by high-frequency
  events (typing, scrolling, resizing).

## Testing

- Write tests with the framework, runner and libraries the repository already uses, in its existing structure.
  Test code follows every rule in this skill: it is linted, formatted and type-checked like application code, with no
  `any`, no non-null assertion and no unhandled promise.
- Test components through what the user sees and does: query by role and accessible name
  (`getByRole("button", { name: "Save" })`), act through user events, and assert on the visible result. The reason:
  such tests survive refactoring, and they fail when the accessible name is missing, which is itself a defect.
- Type every mock and fixture with the real type it stands in for, built through the same schema or factory the code
  uses. Mock at the boundary the code crosses (the network, the SDK client), never the module under test.
- Await every asynchronous assertion and user event.
- Never delete, skip or weaken a test, a fixture or an assertion to make a change pass, and never change the
  expected behaviour to match a wrong implementation. Fix the implementation, or correct the test when the
  requirement proves the test wrong.
- For tier 2 tooling (the machinery that builds the product, as the project's instructions define it), write no test
  or check suite (Tooling and completion checks).

## Tooling and completion checks

- Satisfy the tooling while writing: the compiler's strict options, the repository's ESLint configuration, and
  Prettier. Write code clean enough that every check reports nothing on its first run. Treat laziness, an unhandled
  edge case or a formatting finding as a failed task.
- Deliver correct imports, types, TSDoc and formatting in the first draft: no unused import, every import resolvable,
  type-only imports marked, lines within 80 columns.
- **Never suppress or loosen a check.** Never write `eslint-disable` in any form, `@ts-ignore`, `@ts-expect-error`
  or `@ts-nocheck`. Never change the compiler, linter or formatter configuration, add a file to an ignore list,
  lower a severity, or install an alternative tool to get past a finding. Fix the code. When a finding cannot be
  fixed in the code, such as a library that offers no API compatible with a rule, stop and report it, with the rule,
  the file, the library and the reason, as unresolved; never leave it unreported.
- Wrap an untyped or loosely typed third-party API at the edge, in one typed function or component, so untyped values
  never travel inward. Type its callbacks with the types the library's own declarations or its `@types` package
  export. Where no declarations exist, write a declaration module that describes only the members the code uses,
  each checked against the installed library's source and documentation; never invent one. Where no shape can be
  stated, accept `unknown` and narrow it.
- Fix every finding in the repository you work in, including findings that were there before your change. The
  repository passes its checks when you finish, not only the lines you touched.
- Where the repository's hooks run ESLint, Prettier and `tsc` on each edit and at commit, fix every finding they
  report. Before finishing, run the repository's own full check command (its `lint` task) and its test command, and
  fix everything they report. Never bypass a hook (`--no-verify`).
- Run the repository's code generation check when a schema, a contract or another source of generated code changes,
  and build the project when the change can affect the build (configuration, dependencies, Next.js route
  conventions, Server and Client boundaries).
- A clean static check is not proof of correct behaviour. A compile is not runtime correctness, a clean lint is not
  type safety, and a passing type check is not a correct contract. Probe the changed producer and its consumer once
  with realistic input, and exercise a changed component in its real environment: render the page in the browser, run
  the screen on a simulator or device, call the changed endpoint or script.
- For tier 2 tooling (the machinery that builds the product, as the project's instructions define it), that probe is
  the sanity check. It is a throwaway, scoped to what changed: it is not kept, committed, wired into a hook, or run
  again by a later step. No test or check suite exists for tier 2 tooling and none is written; the owner's pipeline
  run is the test.
- Report every check you could not run, with the reason. Never report a check as passed that did not run.
