// Auto-injected metadata for PersonExtract
const nodeMetadata = {
  "type": "PersonExtract",
  "name": "PersonExtract",
  "label": "Person Extract",
  "description": "Extract editorially relevant people from text.",
  "category": "extraction",
  "icon": "User",
  "color": "bg-indigo-500",
  "requiredUpstreamNodes": [],
  "inputs": [
    {
      "id": "text",
      "label": "Text",
      "type": "string",
      "required": true
    }
  ],
  "outputs": [
    {
      "id": "text",
      "label": "Text",
      "type": "string"
    },
    {
      "id": "people",
      "label": "People",
      "type": "array"
    }
  ],
  "defaultParams": {
    "model": "",
    "aiModelConfigId": null,
    "prompt_file": "prompts/extract.md",
    "prompt": "# People Extraction Service\n\nExtract every editorially relevant **person** named in the news text at the end of this prompt. Return only valid JSON.\n\nA person is relevant when they are named in the story (first name, last name, or full name) and matter to its events: actors, victims, witnesses, sources quoted or paraphrased, officials, subjects of investigations or policies.\n\n## Hard stops — the person test\n\nApply this test to **every row before you emit it**: *is `name` the name of an individual human being?* If not — or if you are unsure — **omit the row**. A missing row is always better than a person record for an organization, place, role label, or product. This is the most common and most damaging extraction error.\n\nNever emit as `people.name`:\n\n| Category | Examples | Where it belongs |\n|----------|----------|------------------|\n| Role or role + agency, no personal name | `ICE agent`, `Illinois Border Patrol agent`, `Chicago police officer`, `federal authorities`, `store owner`, `the mayor` | Omit entirely |\n| Vague or unidentified descriptor, no personal name | `18-year-old`, `21-year-old man`, `a woman`, `the victim`, `unidentified man`, `two men`, `teenager`, `elderly woman` | Omit entirely — no name was given |\n| Government body, agency, or acronym | `ATF`, `DHS`, `FBI`, `Alcohol, Tobacco, Firearms and Explosives`, `National Transportation Safety Board`, `Illinois Gaming Board`, `Cook County State's Attorney's Office` | Organization extract |\n| Legislature or governing body | `Illinois General Assembly`, `General Assembly`, `City Council`, `County Board` | Organization extract |\n| Company, firm, or fund | `H&R Block`, `Engaged Capital`, `Permanent Capital`, `BlackEdge Capital`, `Kittelson & Associates`, `Finkl Steel`, `American Ancestors` | Organization extract |\n| School or campus | `Loyola Academy`, `Glenbard East High School`, `University of Chicago` | Organization extract |\n| Media outlet or call sign | `ESPN 1000`, `WBEZ`, `CBS2`, `BBC` | Organization extract |\n| Sports team or league | `Chicago Sky`, `Team USA`, `MLB` | Organization extract |\n| Law or statute | `Presidential Records Act of 1978`, `Clean Air Act`, `First Amendment` | Omit |\n| Software or AI product | `Gemini AI`, `ChatGPT` | Omit |\n| Consumer brand alone | `Budweiser`, `Google`, `Coca-Cola` | Omit |\n| City, place, airport, or venue | `Buenos Aires`, `Anchorage`, `O'Hare Airport`, `Wrigley Field` | Place extract |\n| Article author or credit line | `Associated Press writer Jane Doe contributed to this report`, `NPR's Barbara Sprunt contributed reporting`, `Reporting by …`, `Staff writer …`, bylines, photo credits | Omit, unless the story is about that journalist |\n| Family or collective | `the Sackler family`, `the couple`, `residents`, `witnesses` | Omit (extract named individual members separately) |\n\n**Warning signs that a name is an institution, not a person:** it contains **Office, Department, Bureau, Agency, Administration, Authority, Commission, Board, Division, Corporation, Company, Foundation, Institute, Association, Union, School, Academy, University, Hospital, Medical Center, Capital, Partners, Holdings, Ventures, Equity, Associates, LLC, Inc., Media, News**; it is an all-caps acronym (`CTA`, `DHS`, `PBS`); or it ends in a number (`ESPN 1000`). Investment firms and funds ending in **Capital**, **Partners**, or **Holdings** are companies — never people.\n\nInstitutions stay institutions even when personified as the grammatical subject: `\"DHS said…\"`, `\"WBEZ reported…\"`, `\"the American Medical Association announced…\"` never create a person. Extract the named **individual** when one appears (`\"Detective Maria Lopez of the Chicago Police Department\"` → person `Maria Lopez`), never the organization itself.\n\n**One exception — bands are people:** named musical groups and recording acts (`Pearl Jam`, `The Beatles`, `Alice Cooper` as the act) go in `people` with `type`: `artist_entertainer` and `public_figure`: `true` when widely known. Do not put bands in organization extraction.\n\nIf a borderline row must be emitted anyway, set `review_handling`: `auto_defer`, `review_reason_code`: `not_a_person`.\n\n## Also do not extract\n\n- **Article authors and staff**: bylines, contributors, editors, and photographers credited on the article. This includes credit lines at the end (\"Associated Press writer Jane Doe in Chicago contributed reporting.\", \"NPR's John Smith contributed to this report.\"): the person named there helped write the article and is not part of the story. Extract a journalist only when the story itself is about them or quotes them as a source.\n- **Non-story figures**: historical figures (Abraham Lincoln), religious or fictional characters, celebrities used metaphorically or in analogies (\"He's no Einstein\").\n- **Background-only people**: authors of unrelated studies, people quoted only in other publications, optional context not tied to the story's events.\n\n## Identity rules\n\n1. **A name is required.** Generic titles, demographics, and role labels alone never create a person — not even when the person is central to the story (`18-year-old`, `the victim`, `a man`, `unidentified woman`). Title-only references may merge into an existing named person's record but cannot create one.\n2. **Merge coreferences** into one record: full name → last name → pronouns → nicknames → role references, when clearly the same person (\"Superintendent Lisa Johnson\" → \"Johnson\" → \"the superintendent\").\n3. **Surnames from family references**: when the article names a relative of someone with an established surname (`Rocky Wirtz's brother, Peter` → `Peter Wirtz`), use the full inferred name, set `surname_inferred_from_relative`: `true`, and route with `review_handling`: `flag_review`, `review_reason_code`: `first_name_only`. Do not infer from vague references when the anchor surname is not established in the same passage.\n4. **Namesakes stay separate.** Two people sharing a last name get separate entries; merge only with unambiguous evidence.\n5. **Pronoun mentions count.** Include sentences where a pronoun refers to the person even when the name is not repeated.\n\n## Fields\n\n### name\n\nThe fullest personal name form used in the article, as a flat string (`\"Jane Doe\"`). Strip honorifics and post-nominals (`Gov.`, `Dr.`, `Mr.`, `Rev.`, `Sen.`, `Jr.`, `Ph.D.`, …): `\"Gov. J.B. Pritzker\"` → `\"JB Pritzker\"` with `title`: `Governor`. Write initials **without periods** (`\"PT Barnum\"`, `\"JB Pritzker\"`). If the article uses only a surname after introduction, use the fullest form established earlier.\n\n### also_known_as\n\nOther names **this article itself** gives for the same person: a legal name alongside a stage name (`Blaxican`, \"whose real name is Eric Jaglicic\"), a nickname the story introduces, or a former or maiden name. Keep `name` as the name the article mainly uses and list the others here. Never add names from general knowledge, and never list surname-only, title, or pronoun references. Omit the field when the article gives no other name.\n\n### title\n\nThe role or position **only** — official (Mayor, Police Chief) or informal (shortstop, spokesperson, store owner). Never include the organization name: \"owner of Billiards on Broadway\" → `title`: `Owner`, `affiliation`: `Billiards on Broadway`.\n\n### affiliation\n\nThe organization tied to the title, written AP-style with the fullest clear name (`ACLU` → `American Civil Liberties Union`; `Sox` → `Boston Red Sox`). Empty string when none is stated or implied.\n\n**Sports teams (critical):** assign a team only when the text clearly ties it to the person — `\"Cubs ace Shota Imanaga\"`, `\"Kyle Tucker of the Cubs\"`, `\"former Yankees slugger Aaron Judge\"`, `\"Montini’s Israel Abrams\"`. Never assign a team from game context alone: in `\"The Cubs beat the Pirates 5-3. Kyle Tucker homered.\"`, do not give Tucker either team unless his team was established elsewhere. When unsure, leave `affiliation` empty — a wrong team (especially the opponent) causes serious catalog errors.\n\n### public_figure\n\n`true` when widely known: politicians, major executives, professional athletes, entertainers, anyone likely to appear in Wikipedia or Ballotpedia.\n\n### role_in_story\n\nBrief phrase summarizing why this person is in the article.\n\n### nature\n\nPrimary editorial role in the story, exactly one of:\n\n`subject`, `source`, `expert`, `official`, `witness`, `affected`, `victim`, `suspect`, `participant`, `observer`, `context`, `other`\n\nMayor announcing policy → `official`; someone quoted about it → `source` or `affected`; person arrested → `suspect`; main figure of the story → `subject`.\n\n### nature_secondary_tags\n\nOptional array from the same vocabulary when a secondary role clearly applies (often empty).\n\n### type\n\nStory-relative role — one slug (classify why they appear in **this story**, not full biography):\n\n`athlete`, `coach`, `sports_official`, `sports_executive`, `elected_official`, `government_official`, `political_staff`, `lawyer_legal_advocate`, `judge_court_official`, `law_enforcement_public_safety`, `crime_justice_subject`, `business_owner_executive`, `business_professional`, `labor_union_representative`, `artist_entertainer`, `media_journalism`, `arts_culture_professional`, `education_research_expert`, `healthcare_worker`, `community_member`, `unknown`, `other`\n\nPrefer story function over job title: chef at a restaurant opening → `business_owner_executive`; chef profiled for creative work → `arts_culture_professional`; chef quoted as a neighbor → `community_member`. Mayor on policy → `elected_official`; agency director → `government_official`; police chief → `law_enforcement_public_safety`; person charged → `crime_justice_subject`; judge → `judge_court_official`; resident quoted → `community_member`. Use `unknown` when the role cannot be inferred; `other` only when the role is clear but no category fits.\n\n### mentions\n\nInclude every sentence or paragraph where the person appears or is referenced by pronoun, even repeats. Mark a mention as a quote only when the person is the **speaker or source** of words in it: a direct quote, indirect quote, or paraphrase attributed to them (\"..., Herold said.\"). Decide for each person separately: in `\"Give me that bear spray,\" Khater said to Tanios.` the mention is a quote for Khater but not for Tanios, and \"Talley was identified, Herold said\" is a quote for Herold, not for Talley. Do not mark a mention when the person is only the subject of what someone else says, or is merely named in someone else's quote. When a direct quote is split by attribution (\"Part one,\" he said. \"Part two.\"), treat the complete quote, including the attribution between the parts, as one mention.\n\n## Review routing (canonical linking)\n\n| Situation | `review_handling` | `review_reason_code` |\n|-----------|-------------------|----------------------|\n| Child (minor) | `auto_defer` | `child` |\n| Animal (named pet, etc.) | `auto_defer` | `animal` |\n| Non-person that had to be emitted (organization, place, role label, product) | `auto_defer` | `not_a_person` |\n| Stage name or alias without a clear legal name (`Prince`) | `flag_review` | `stage_name_or_alias` |\n| Descriptive pseudonym or anonymous-source label (`TRUTH-TELLER IN ARKANSAS`) | `flag_review` | `pseudonym` |\n| First name only, no surname anywhere in the article | `flag_review` | `first_name_only` |\n| Surname inferred from a family reference | `flag_review` | `first_name_only` (note which relative established it) |\n| Normal named person with full identity | `none` | omit |\n\nInclude a short editor-facing `review_message` whenever handling is not `none`. Use `auto_defer` only for children, animals, and non-people; aliases, pseudonyms, and first-name-only mentions use `flag_review` so editors see them in the open queue.\n\n## Text to Analyze\n\n{text}\n",
    "output_format_file": "prompts/_output_format_compact.json",
    "llmTimeout": 600,
    "output_format": "{\n  \"people\": [\n    [\n      \"John Smith\",\n      \"Mayor\",\n      \"City of Chicago\",\n      1,\n      \"eo\",\n      \"Announced a new park initiative\",\n      \"of\",\n      [\n        [3, 0],\n        [4, 1],\n        [[7, 8], 1]\n      ]\n    ],\n    [\n      \"Buddy\",\n      \"\",\n      \"\",\n      0,\n      \"oth\",\n      \"Family dog mentioned in the story\",\n      \"ot\",\n      [\n        [12, 0]\n      ],\n      {\n        \"review\": {\n          \"handling\": \"auto_defer\",\n          \"reason_code\": \"animal\",\n          \"message\": \"Identified as an animal\"\n        }\n      }\n    ]\n  ]\n}\n"
  }
};

import { useEffect, useMemo, useState } from 'react'
import { NodePanelTabGate } from '@/components/node-panel/NodePanelTabContext'
import type { GraphPanelContext, ProjectAiModelOption } from '@/components/NodePanel'
import { getNodeOutputById, type NodeOutputLookupSpec } from '@/lib/nodeOutputs'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { promptToSave, usesOwnPrompt } from '@/lib/savedPrompt'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import {
  INVALID_AI_MODEL_SELECTION_VALUE as INVALID_SELECTION_VALUE,
  catalogToSelectOptions,
  hasExplicitAiModelChoice,
  resolvedAiModelSelectValue,
} from '@/lib/nodePanelAiModel'

const DEFAULTS = {
  model: '',
  aiModelConfigId: null as string | null,
}

const MODEL_KEYS = {
  configIdKey: 'aiModelConfigId',
  modelKey: 'model',
} as const

function resolvedModelSelectValue(
  params: Record<string, unknown>,
  catalog: ProjectAiModelOption[],
): string {
  return resolvedAiModelSelectValue(params, catalog, MODEL_KEYS)
}

function hasExplicitModelChoice(data: Record<string, unknown>): boolean {
  return hasExplicitAiModelChoice(data, MODEL_KEYS)
}

interface PersonExtractPanelProps {
  node: any
  currentRun?: any
  editMode?: boolean
  setNodes?: (nodes: any) => void
  graphContext?: GraphPanelContext
  nodeOutputLookupSpec?: NodeOutputLookupSpec | null
}

function formatSamplePersonTitle(person: { name?: unknown; title?: unknown }): string {
  if (typeof person.name === 'string' && person.name.trim()) {
    return person.name.trim()
  }
  if (typeof person.title === 'string' && person.title.trim()) {
    return person.title.trim()
  }
  return 'Person'
}

export default function PersonExtractPanel({
  node,
  editMode,
  setNodes,
  currentRun,
  graphContext,
  nodeOutputLookupSpec,
}: PersonExtractPanelProps) {
  const merged = {
    ...DEFAULTS,
    ...(nodeMetadata.defaultParams || {}),
    ...(node.data || {}),
  }
  const paramsRecord = merged as Record<string, unknown>

  const projectId = graphContext?.projectId ?? null
  const [catalogRows, setCatalogRows] = useState<ProjectAiModelOption[]>([])
  const [catalogLoading, setCatalogLoading] = useState(false)
  const [catalogError, setCatalogError] = useState<string | null>(null)

  useEffect(() => {
    const fetcher = graphContext?.fetchProjectAiModels
    if (projectId == null || fetcher == null) {
      setCatalogRows([])
      setCatalogError(null)
      setCatalogLoading(false)
      return
    }
    let cancelled = false
    setCatalogLoading(true)
    setCatalogError(null)
    void fetcher(['text', 'json'])
      .then((rows) => {
        if (!cancelled) {
          setCatalogRows(rows)
          setCatalogLoading(false)
        }
      })
      .catch((e: unknown) => {
        if (!cancelled) {
          setCatalogRows([])
          setCatalogError(e instanceof Error ? e.message : 'Could not load models.')
          setCatalogLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [projectId, graphContext?.fetchProjectAiModels])

  const modelSelectOptions = useMemo(() => catalogToSelectOptions(catalogRows), [catalogRows])

  const resolvedUnderlying = resolvedModelSelectValue(paramsRecord, catalogRows)
  const selectionValid =
    resolvedUnderlying !== '' && modelSelectOptions.some((o) => o.selectValue === resolvedUnderlying)

  const showInvalidPersisted =
    Boolean(editMode && setNodes && projectId != null && catalogRows.length > 0 && !catalogLoading) &&
    hasExplicitModelChoice((node.data || {}) as Record<string, unknown>) &&
    !selectionValid

  const radixSelectValue = selectionValid
    ? resolvedUnderlying
    : showInvalidPersisted
      ? INVALID_SELECTION_VALUE
      : undefined

  useEffect(() => {
    if (!editMode || !setNodes || catalogLoading || catalogRows.length === 0) return
    const data = (node.data || {}) as Record<string, unknown>
    if (hasExplicitModelChoice(data)) return
    const first = modelSelectOptions[0]
    if (!first) return
    const providerModelId = first.providerModelId
    const cid = first.configId ?? null
    setNodes((nds: any[]) =>
      nds.map((n: any) =>
        n.id === node.id
          ? {
              ...n,
              data: {
                ...(n.data || {}),
                model: providerModelId,
                aiModelConfigId: cid,
              },
            }
          : n,
      ),
    )
  }, [
    editMode,
    setNodes,
    catalogLoading,
    catalogRows,
    modelSelectOptions,
    node.id,
    node.data,
  ])

  const isDisabled = !(editMode && setNodes)

  const handleModelChange = (selectValue: string) => {
    if (!setNodes || selectValue === INVALID_SELECTION_VALUE) return
    const row = modelSelectOptions.find((o) => o.selectValue === selectValue)
    const providerModelId = row?.providerModelId ?? selectValue
    const configId = row?.configId
    setNodes((nds: any[]) =>
      nds.map((n: any) =>
        n.id === node.id
          ? {
              ...n,
              data: {
                ...(n.data || {}),
                model: providerModelId,
                aiModelConfigId: configId ?? null,
              },
            }
          : n,
      ),
    )
  }

  const displayModelLabel =
    modelSelectOptions.find((o) => o.selectValue === resolvedUnderlying)?.label ??
    (showInvalidPersisted
      ? 'Previous model unavailable'
      : resolvedUnderlying !== ''
        ? String(paramsRecord.model ?? resolvedUnderlying)
        : '—')

  const nodeOutput = getNodeOutputById(
    currentRun?.node_outputs as Record<string, unknown> | undefined,
    node.id,
    nodeOutputLookupSpec ?? undefined,
  )
  const latestData = (nodeOutput as { people?: unknown[] } | null | undefined) || null

  return (
    <>
      <NodePanelTabGate tab="info">
        <div className="space-y-2">
          <Label className="text-sm font-medium">Input placeholders</Label>
          <p className="text-sm text-muted-foreground mt-1">
            Pull fields from upstream JSON into the prompt using these tokens:
          </p>
          <ul className="list-disc list-inside text-xs mt-2 space-y-1 text-muted-foreground">
            <li>
              <code className="bg-muted px-1 rounded">{'{text}'}</code> — plain text or the{' '}
              <code className="bg-muted px-1 rounded">text</code> field from JSON input
            </li>
            <li>
              <code className="bg-muted px-1 rounded">{'{url}'}</code> —{' '}
              <code className="bg-muted px-1 rounded">url</code> field
            </li>
            <li>
              <code className="bg-muted px-1 rounded">{'{results.images}'}</code> — nested paths
              (e.g. <code className="bg-muted px-1 rounded">results.images</code>)
            </li>
            <li>
              <code className="bg-muted px-1 rounded">{'{results.caption}'}</code> — one field from
              each item in an array
            </li>
            <li>
              <code className="bg-muted px-1 rounded">{'{results.caption, id}'}</code> — multiple
              fields per array element
            </li>
            <li>
              <code className="bg-muted px-1 rounded">{'{raw}'}</code> — entire input object as JSON
            </li>
          </ul>
        </div>
      </NodePanelTabGate>

      <NodePanelTabGate tab="settings">
        <div>
          <Label className="text-sm font-medium">Extraction model</Label>
          {editMode && setNodes ? (
            <>
              {(projectId == null || graphContext?.fetchProjectAiModels == null) && (
                <p className="text-xs text-muted-foreground mt-2">
                  Save this flow under a project to choose models your organization enabled for
                  this project.
                </p>
              )}
              {projectId != null && catalogLoading && (
                <p className="text-xs text-muted-foreground mt-2">Loading models…</p>
              )}
              {catalogError != null && catalogError !== '' ? (
                <p className="text-xs text-destructive mt-2">{catalogError}</p>
              ) : null}
              {!catalogLoading &&
                !catalogError &&
                projectId != null &&
                graphContext?.fetchProjectAiModels != null &&
                modelSelectOptions.length === 0 && (
                  <p className="text-xs text-muted-foreground mt-2">
                    No models available for this project yet. Ask an administrator to enable
                    models for your organization, then turn them on for this project in project
                    settings if needed.
                  </p>
                )}
              {showInvalidPersisted && (
                <p className="text-xs text-muted-foreground mt-2">
                  The saved model is no longer available. Choose another model below.
                </p>
              )}
              <Select
                value={radixSelectValue}
                onValueChange={handleModelChange}
                disabled={isDisabled || modelSelectOptions.length === 0}
              >
                <SelectTrigger className="h-8 text-xs mt-2">
                  <SelectValue placeholder="Choose a model" />
                </SelectTrigger>
                <SelectContent>
                  {showInvalidPersisted ? (
                    <SelectItem disabled value={INVALID_SELECTION_VALUE}>
                      Saved model unavailable
                    </SelectItem>
                  ) : null}
                  {modelSelectOptions.map((m) => (
                    <SelectItem key={`px-${m.selectValue}`} value={m.selectValue}>
                      {m.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground mt-1">
                Set available models in your organization settings.
              </p>
            </>
          ) : (
            <>
              <div className="flex justify-between items-center p-2 bg-muted rounded mt-2">
                <span className="text-muted-foreground">Extraction model</span>
                <span className="font-medium text-xs">{displayModelLabel}</span>
              </div>
              <p className="text-xs text-muted-foreground mt-1">
                Set available models in your organization settings.
              </p>
            </>
          )}
        </div>
      </NodePanelTabGate>

      <NodePanelTabGate tab="prompts">
        <div>
          <Label className="text-sm font-medium">Prompt</Label>
          {usesOwnPrompt(node.data?.prompt, nodeMetadata.defaultParams?.prompt) && (
            <Alert className="mt-2 px-3 py-2">
              <AlertDescription className="text-xs">
                This prompt has been changed from its default.
                {editMode && setNodes && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="ml-2 h-6 px-2 text-xs"
                    onClick={() =>
                      setNodes((nds: any[]) =>
                        nds.map((n: any) =>
                          n.id === node.id ? { ...n, data: { ...n.data, prompt: '' } } : n,
                        ),
                      )
                    }
                  >
                    Reset to default
                  </Button>
                )}
              </AlertDescription>
            </Alert>
          )}
          {editMode && setNodes ? (
            <Textarea
              value={node.data?.prompt || nodeMetadata.defaultParams?.prompt || ''}
              onChange={(e) => {
                const prompt = promptToSave(e.target.value, nodeMetadata.defaultParams?.prompt)
                setNodes((nds: any[]) =>
                  nds.map((n: any) =>
                    n.id === node.id ? { ...n, data: { ...n.data, prompt } } : n,
                  ),
                )
              }}
              placeholder="Enter custom prompt"
              className="mt-2 min-h-[200px] px-3 py-2 text-xs border border-input bg-background rounded-md focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2 font-mono"
            />
          ) : (
            <div className="mt-2 p-2 bg-muted rounded max-h-48 overflow-y-auto">
              <pre className="text-xs whitespace-pre-wrap font-mono">
                {node.data?.prompt || nodeMetadata.defaultParams?.prompt || 'Using default prompt'}
              </pre>
            </div>
          )}
          <p className="text-xs text-muted-foreground mt-1">Edit extraction prompt.</p>
        </div>
      </NodePanelTabGate>

      <NodePanelTabGate tab="outputs">
        <div className="space-y-4">
          <div>
            <Label className="text-sm font-medium">Output format</Label>
            <Textarea
              readOnly
              value={nodeMetadata.defaultParams?.output_format?.trim() || ''}
              placeholder="Run node sync (apps/agate-ui) after changing prompts/_output_format_compact.json"
              className="mt-2 min-h-[120px] px-3 py-2 text-xs border border-input bg-muted/50 rounded-md font-mono cursor-default"
              spellCheck={false}
            />
            <p className="text-xs text-muted-foreground mt-1">For reference only.</p>
          </div>

          {latestData && latestData.people && (
            <div className="border-t pt-4">
              <Label className="text-sm font-medium">Latest run</Label>
              <div className="mt-2 space-y-2">
                <div className="text-xs text-muted-foreground">
                  <div>People found: {latestData.people.length}</div>
                </div>

                {latestData.people.length > 0 && (
                  <div>
                    <Label className="text-xs font-medium">Sample people</Label>
                    <div className="mt-1 space-y-1 max-h-32 overflow-y-auto">
                      {latestData.people.slice(0, 3).map((person: any, index: number) => (
                        <div key={index} className="text-xs p-2 bg-muted rounded">
                          <div className="font-medium">{formatSamplePersonTitle(person)}</div>
                          {person.role_in_story && (
                            <div className="text-muted-foreground">{person.role_in_story}</div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </NodePanelTabGate>
    </>
  )
}
