<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import Dialog from './Dialog.svelte';
	import FilterBar from './FilterBar.svelte';
	import LinkDialog from './LinkDialog.svelte';
	import ModTable from './ModTable.svelte';
	import QuickTabs from './QuickTabs.svelte';
	import SelectionBar from './SelectionBar.svelte';
	import UnlinkDialog from './UnlinkDialog.svelte';
	import UnmanagedMods from './UnmanagedMods.svelte';
	import {
		browseCatalog,
		disableMod,
		enableMod,
		listFavorites,
		listMods,
		listModSets,
		listSptReleases,
		saveModSet,
		status,
		suggestLinks,
		updateMod,
		type CatalogEntry,
		type LinkSuggestion,
		type LinkSuggestions,
		type ManualMod,
		type ModInfo,
		type ModType,
		type StatusReport
	} from '$lib/api/client';
	import {
		categoriesOf,
		chipCounts,
		disabledIds,
		filterEntries,
		linkInstalled,
		rowState,
		sortEntries,
		type FilterContext,
		type ModFilter,
		type ModSort,
		type SortKey
	} from '$lib/modfilter';
	import {
		activeQuickTab,
		applyQuickTab,
		installableVersions,
		pillDefinitions,
		showsInstalledColumns,
		sortForTab,
		type QuickTabId
	} from '$lib/filterpills';
	import { filtersEqual, getFilter, setFilter, subscribeFilter } from '$lib/filterstate';
	import { linkedLocalRows, suggestionFor, suggestionsText } from '$lib/forgelinks';
	import { findSet } from '$lib/modsets';
	import {
		beginRun,
		CHANGING_NOTE,
		changesMods,
		getOperations,
		reportChange,
		subscribeOperations
	} from '$lib/operations';
	import {
		bulkActions,
		pruneSelection,
		runBulk,
		type BulkActionId,
		type BulkProgress
	} from '$lib/selection';
	import { setCommandMods, setSearchEnabled, setSubNav } from '$lib/shellstate';
	import { updatableFromCatalog, type UpdateTarget } from '$lib/updateall';
	import { cached, invalidate } from '$lib/viewcache';
	import { keptMessages, notPutBackMessages, warningMessages } from '$lib/warnings';

	interface Props {
		path: string;
		refreshKey: number;
		locked: boolean;
		sptVersion: string | null;
		/** The page around the view shows the progress of an "Update all". */
		updating?: boolean;
		/** What the last operations that worked still have to say. */
		warnings?: string[];
		/** Open the review of the suggested Forge links as soon as there are some. */
		reviewLinks?: boolean;
		onbusy: (busy: boolean) => void;
		onupdatable: (targets: UpdateTarget[]) => void;
		onstatus?: (report: StatusReport) => void;
		/** The review was shown, or there is nothing to review. */
		onreviewed?: () => void;
	}

	let {
		path,
		refreshKey,
		locked,
		sptVersion,
		updating = false,
		warnings = $bindable([]),
		reviewLinks = false,
		onbusy,
		onupdatable,
		onstatus,
		onreviewed
	}: Props = $props();

	const restored = getFilter();

	let chips = $state(new Set(restored.chips));
	let category: string | null = $state(restored.category);
	let search = $state(restored.search);
	let judgedVersion: string | undefined = $state(restored.sptVersion);
	let installable: string[] = $state([]);
	let favorites: number[] = $state([]);
	let entries: CatalogEntry[] = $state([]);
	let mods: ModInfo[] = $state([]);
	let unmanaged: ManualMod[] = $state([]);
	let unmanagedError = $state('');
	let answeredLinks = $state.raw<(LinkSuggestions & { gameDir: string }) | null>(null);
	let linksError = $state('');
	let linkReview = $state.raw<{
		gameDir: string;
		suggestions: LinkSuggestion[];
		target: string | null;
	} | null>(null);
	let unlinkTarget = $state.raw<{ gameDir: string; name: string } | null>(null);
	let linkBusy = $state(false);
	let loading = $state(false);
	let error = $state('');
	let bulkError = $state('');
	let bulkProgress: BulkProgress | null = $state(null);
	let selected = $state(new Set<number>());
	let setName = $state('');
	let namingSet = $state(false);
	let savingSet = $state(false);
	let setNote = $state('');
	let setError = $state('');
	let replaceName = $state('');
	let operations = $state.raw(getOperations());
	let adopting: string | null = $state(null);
	// Row operations from before this view was there; nothing here shows their progress.
	let earlierRows = $state.raw(getOperations().rows);
	let reportedBusy = false;
	let requestId = 0;
	let releaseRequestId = 0;
	let unmanagedRequestId = 0;
	let linksRequestId = 0;
	let seenRefreshKey: number | null = null;
	let now = $state(Date.now());

	let replacePrompt = $derived(
		replaceName !== '' && replaceName.toLowerCase() === setName.trim().toLowerCase()
	);
	let busyIds = $derived(
		new Set(operations.rows.filter((row) => row.gameDir === path).map((row) => row.modId))
	);
	let changedElsewhere = $derived(
		earlierRows.length > 0 ||
			(operations.running &&
				!updating &&
				bulkProgress === null &&
				adopting === null &&
				!linkBusy)
	);
	let disabled = $derived(disabledIds(entries, mods));
	let installed = $derived(linkInstalled(entries, mods));
	let linkedLocalIds = $derived(linkedLocalRows(entries, installed));
	let links = $derived(answeredLinks?.gameDir === path ? answeredLinks : null);
	let modTypes = $derived(
		new Map<number, ModType>([...installed].map(([id, mod]) => [id, mod.mod_type]))
	);
	let favoriteIds = $derived(new Set(favorites));
	let sort = $state<ModSort | null>(null);
	let filter = $derived<ModFilter>({ chips, category, search, sptVersion: judgedVersion });
	let context = $derived<FilterContext>({
		favorites: favoriteIds,
		disabled,
		modTypes,
		now
	});
	let quickTab = $derived(activeQuickTab(filter));
	let rows = $derived(sortEntries(filterEntries(entries, filter, context), sort));
	let counts = $derived(chipCounts(entries, filter, context));
	let categories = $derived(categoriesOf(entries));
	let selectedTargets = $derived(
		rows
			.filter((entry) => selected.has(entry.mod.id))
			.map((entry) => ({
				modId: entry.mod.id,
				name: installed.get(entry.mod.id)?.name ?? entry.mod.name,
				state: rowState(entry, disabled)
			}))
	);
	let actions = $derived(bulkActions(selectedTargets));

	onMount(() => {
		setSearchEnabled(true);
		setSubNav([], null);
		const unsubscribeFilter = subscribeFilter(adopt);
		const stopOperations = subscribeOperations((next) => {
			if (
				(next.running && !operations.running) ||
				next.rows.length > operations.rows.length
			) {
				warnings = [];
			}
			operations = next;
			earlierRows = earlierRows.filter((row) => next.rows.includes(row));
			if (changesMods(next) !== reportedBusy) {
				reportedBusy = !reportedBusy;
				onbusy(reportedBusy);
			}
		});
		return () => {
			stopOperations();
			requestId += 1;
			releaseRequestId += 1;
			unmanagedRequestId += 1;
			linksRequestId += 1;
			setSearchEnabled(false);
			setSubNav([], null);
			setCommandMods([]);
			unsubscribeFilter();
		};
	});

	$effect(() => {
		setCommandMods(
			rows.map((entry) => ({
				id: entry.mod.id,
				name: entry.mod.name,
				author: entry.mod.author
			}))
		);
	});

	$effect(() => {
		if (!filtersEqual(filter, getFilter())) {
			setFilter(filter);
		}
	});

	$effect(() => {
		sort = sortForTab(untrack(() => sort), quickTab);
	});

	$effect(() => {
		const ids = rows.map((entry) => entry.mod.id);
		const pruned = pruneSelection(untrack(() => selected), ids);
		if (pruned.size !== untrack(() => selected).size) {
			selected = pruned;
		}
	});

	function adopt(next: ModFilter): void {
		if (filtersEqual(next, filter)) {
			return;
		}
		chips = new Set(next.chips);
		category = next.category;
		search = next.search;
		judgedVersion = next.sptVersion;
	}

	function setFilterAndState(next: ModFilter): void {
		chips = new Set(next.chips);
		category = next.category;
		search = next.search;
		judgedVersion = next.sptVersion;
		setFilter(next);
	}

	function pickTab(tab: QuickTabId): void {
		setFilterAndState(applyQuickTab(filter, tab));
	}

	function toggleSort(key: SortKey): void {
		if (sort?.key === key) {
			sort = sort.descending ? null : { key, descending: true };
		} else {
			// Numeric/date columns start descending (biggest/newest first).
			sort = { key, descending: key === 'downloads' || key === 'updated' };
		}
	}

	$effect(() => {
		// Any mutating action bumps `refreshKey`, so the cached views for this
		// game directory are stale then.
		if (seenRefreshKey !== null && seenRefreshKey !== refreshKey) {
			invalidate(path);
		}
		seenRefreshKey = refreshKey;
		void load(path, judgedVersion);
	});

	// Runs after the effect above, which drops the cached status once it is stale.
	$effect(() => {
		void loadUnmanaged(path, refreshKey);
	});

	$effect(() => {
		void loadLinks(path, refreshKey);
	});

	$effect(() => {
		if (reviewLinks && linkReview === null && links !== null && links.suggestions.length > 0) {
			openReview(links.suggestions);
		}
	});

	$effect(() => {
		const gameDir = path;
		untrack(() => void loadInstallable(gameDir));
	});

	async function loadUnmanaged(gameDir: string, _refreshKey: number): Promise<void> {
		const request = ++unmanagedRequestId;
		const view = cached(gameDir, 'status', [], () => status(gameDir));
		if (view.value !== undefined) {
			unmanaged = view.value.manual_mods;
		}
		unmanagedError = '';
		try {
			const report = await view.refresh();
			if (request === unmanagedRequestId) {
				unmanaged = report.manual_mods;
				onstatus?.(report);
			}
		} catch (cause) {
			if (request === unmanagedRequestId) {
				unmanagedError = cause instanceof Error ? cause.message : String(cause);
			}
		}
	}

	async function loadLinks(gameDir: string, _refreshKey: number): Promise<void> {
		const request = ++linksRequestId;
		const view = cached(gameDir, 'suggest_links', [], () => suggestLinks(gameDir));
		if (view.value !== undefined) {
			answeredLinks = { ...view.value, gameDir };
		}
		linksError = '';
		try {
			const answer = await view.refresh();
			if (request !== linksRequestId) {
				return;
			}
			answeredLinks = { ...answer, gameDir };
			// A running sync reloads this view at its end and may still bring suggestions.
			if (answer.suggestions.length === 0 && answer.notice === '' && !operations.syncing) {
				onreviewed?.();
			}
		} catch (cause) {
			if (request === linksRequestId) {
				linksError = cause instanceof Error ? cause.message : String(cause);
			}
		}
	}

	function openReview(suggestions: LinkSuggestion[]): void {
		linkReview = { gameDir: path, suggestions, target: null };
		onreviewed?.();
	}

	function onForgeLink(mod: ModInfo): void {
		if (mod.forge_id === '') {
			const suggestion = suggestionFor(mod, links?.suggestions ?? []);
			linkReview = { gameDir: path, suggestions: [suggestion], target: mod.name };
		} else {
			unlinkTarget = { gameDir: path, name: mod.name };
		}
	}

	function onLinksSettled(gameDir: string, names: string[]): void {
		if (answeredLinks?.gameDir === gameDir) {
			answeredLinks = {
				...answeredLinks,
				suggestions: answeredLinks.suggestions.filter(({ name }) => !names.includes(name))
			};
		}
	}

	function onAdopted(gameDir: string, target: string): void {
		if (path === gameDir) {
			unmanaged = unmanaged.filter((mod) => mod.path !== target);
		}
	}

	/** Operations on different mods overlap, so each adds to what the others said. */
	function addWarnings(gameDir: string, messages: string[]): void {
		if (path === gameDir) {
			warnings = [...new Set([...warnings, ...messages])];
		}
	}

	/**
	 * The versions the compatibility pill can offer. A release source that
	 * cannot be read keeps the versions loaded so far, so the pill degrades to
	 * the installed version and "All versions" instead of failing the view.
	 */
	async function loadInstallable(gameDir: string): Promise<void> {
		const request = ++releaseRequestId;
		const view = cached(gameDir, 'list_spt_releases', [], () => listSptReleases(gameDir));
		const hit = view.value;
		if (hit !== undefined) {
			adoptInstallable(installableVersions(hit.releases));
		}
		const releases = await view.refresh().catch(() => null);
		if (request === releaseRequestId && releases !== null) {
			adoptInstallable(installableVersions(releases.releases));
		}
	}

	/** A version this game directory cannot install stops judging the list. */
	function adoptInstallable(versions: string[]): void {
		installable = versions;
		if (versions.length > 0 && judgedVersion !== undefined && !versions.includes(judgedVersion)) {
			setFilterAndState({ ...filter, sptVersion: undefined });
		}
	}

	/**
	 * While another SPT version judges the list, the rows are a preview of that
	 * version rather than the state of the installation, so they name no update
	 * targets: the update itself is decided against the installed version.
	 */
	function apply(
		catalog: CatalogEntry[],
		installed: ModInfo[],
		favored: number[],
		sptVersion: string | undefined
	): void {
		entries = catalog;
		mods = installed;
		favorites = favored;
		onupdatable(sptVersion === undefined ? updatableFromCatalog(catalog, installed) : []);
	}

	async function load(gameDir: string, sptVersion: string | undefined): Promise<void> {
		const request = ++requestId;
		now = Date.now();
		const catalogView = cached(gameDir, 'browse_catalog', [sptVersion ?? null], () =>
			browseCatalog(gameDir, 'all', false, sptVersion)
		);
		const modsView = cached(gameDir, 'list_mods', [], () => listMods(gameDir, true));
		const favoritesView = cached(gameDir, 'list_favorites', [], async () => {
			const favored = await listFavorites();
			return favored.mod_ids;
		});
		const catalogHit = catalogView.value;
		const modsHit = modsView.value;
		const favoritesHit = favoritesView.value;
		if (catalogHit !== undefined && modsHit !== undefined && favoritesHit !== undefined) {
			apply(catalogHit, modsHit, favoritesHit, sptVersion);
			loading = false;
		} else {
			loading = true;
		}
		error = '';
		try {
			const [catalog, installed, favored] = await Promise.all([
				catalogView.refresh(),
				modsView.refresh(),
				favoritesView.refresh()
			]);
			if (request !== requestId) {
				return;
			}
			apply(catalog, installed, favored, sptVersion);
		} catch (cause) {
			if (request === requestId) {
				error = cause instanceof Error ? cause.message : String(cause);
			}
		} finally {
			if (request === requestId) {
				loading = false;
			}
		}
	}

	function onFavorites(ids: number[]): void {
		favorites = ids;
		void cached(path, 'list_favorites', [], () => Promise.resolve(ids)).refresh();
	}

	async function runOne(
		gameDir: string,
		id: BulkActionId,
		name: string,
		messages: string[]
	): Promise<void> {
		if (id === 'enable') {
			const { kept_files } = await enableMod(gameDir, name);
			messages.push(...notPutBackMessages(kept_files, `in the folder of ${name}`));
		} else if (id === 'disable') {
			const { kept_files } = await disableMod(gameDir, name);
			messages.push(
				...keptMessages(kept_files, `in the folder of ${name}`, 'you enable it again')
			);
		} else {
			messages.push(...warningMessages([await updateMod(gameDir, name)]));
		}
	}

	async function saveAsSet(): Promise<void> {
		const name = setName.trim();
		if (name === '') {
			return;
		}
		savingSet = true;
		setNote = '';
		setError = '';
		try {
			if (!replacePrompt && findSet(await listModSets(path), name) !== null) {
				replaceName = name;
				return;
			}
			const stored = await saveModSet(path, name);
			namingSet = false;
			setName = '';
			replaceName = '';
			setNote = `The mods that are on now are saved as "${stored.name}".`;
		} catch (cause) {
			setError = cause instanceof Error ? cause.message : String(cause);
		} finally {
			savingSet = false;
		}
	}

	async function runAction(id: BulkActionId): Promise<void> {
		const action = actions.find((entry) => entry.id === id);
		if (action === undefined) {
			return;
		}
		const finish = beginRun();
		if (finish === null) {
			return;
		}
		const gameDir = path;
		bulkError = '';
		const messages: string[] = [];
		try {
			const result = await runBulk(
				action.names,
				(name) => runOne(gameDir, id, name, messages),
				(progress) => (bulkProgress = progress)
			);
			if (path === gameDir) {
				bulkError = result.failed
					.map((failure) => `${failure.name}: ${failure.message}`)
					.join(' · ');
				warnings = [...new Set(messages)];
				selected = new Set();
			}
			reportChange(gameDir);
		} finally {
			bulkProgress = null;
			finish();
		}
	}
</script>

<section>
	<div class="controls">
		<QuickTabs active={quickTab} onselect={pickTab} />
		<FilterBar
			{filter}
			definitions={pillDefinitions(categories, sptVersion, installable)}
			{counts}
			onchange={setFilterAndState}
		/>
		<div class="sets">
			<button type="button" class="btn-sm" onclick={() => (namingSet = true)}>
				Save current mods as set
			</button>
			{#if setNote !== ''}<span class="note">{setNote}</span>{/if}
		</div>
	</div>

	{#if changedElsewhere}
		<p class="note">{CHANGING_NOTE}</p>
	{/if}

	{#if setError !== ''}
		<p class="error-text">{setError}</p>
	{/if}

	{#if error !== ''}
		<p class="error-text">{error}</p>
	{/if}

	{#if bulkError !== ''}
		<p class="error-text">Some mods could not be changed. {bulkError}</p>
	{/if}

	{#if warnings.length > 0}
		<div class="warnings">
			{#each warnings as warning, index (index)}
				<p class="warn-text">{warning}</p>
			{/each}
			<button type="button" class="btn-sm" onclick={() => (warnings = [])}>Got it</button>
		</div>
	{/if}

	{#if unmanagedError !== ''}
		<p class="error-text">Mods that are not managed yet cannot be listed. {unmanagedError}</p>
	{/if}

	{#if unmanaged.length > 0}
		<UnmanagedMods
			{path}
			mods={unmanaged}
			locked={locked || changesMods(operations)}
			bind:adopting
			onadopted={onAdopted}
		/>
	{/if}

	{#if linksError !== ''}
		<p class="error-text">Mods that look like mods on the Forge cannot be listed. {linksError}</p>
	{/if}

	{#if links !== null && links.notice !== ''}
		<p class="note">{links.notice}</p>
	{:else if links !== null && links.suggestions.length > 0}
		{@const { suggestions } = links}
		<div class="links">
			<span>{suggestionsText(suggestions.length)}</span>
			<button type="button" class="btn-sm" onclick={() => openReview(suggestions)}>Review</button>
		</div>
	{/if}

	{#if selected.size > 0}
		<SelectionBar
			count={selected.size}
			{actions}
			busy={changesMods(operations)}
			progress={bulkProgress}
			onrun={(id) => void runAction(id)}
			onclear={() => (selected = new Set())}
		/>
	{/if}

	<ModTable
		{path}
		{rows}
		{disabled}
		{installed}
		locked={locked || operations.running}
		{favoriteIds}
		{selected}
		{sort}
		{loading}
		showInstalledColumns={showsInstalledColumns(quickTab)}
		onsort={toggleSort}
		onselect={(next) => (selected = next)}
		onfavorite={onFavorites}
		{busyIds}
		{linkedLocalIds}
		onforgelink={onForgeLink}
		onwarnings={addWarnings}
	/>
</section>

{#if linkReview !== null && linkReview.gameDir === path}
	<LinkDialog
		{path}
		suggestions={linkReview.suggestions}
		target={linkReview.target}
		{entries}
		locked={locked || changesMods(operations)}
		bind:busy={linkBusy}
		onsettled={onLinksSettled}
		onclose={() => (linkReview = null)}
	/>
{/if}

{#if unlinkTarget !== null && unlinkTarget.gameDir === path}
	<UnlinkDialog
		{path}
		name={unlinkTarget.name}
		locked={locked || changesMods(operations)}
		bind:busy={linkBusy}
		onclose={() => (unlinkTarget = null)}
	/>
{/if}

{#if namingSet}
	<Dialog
		title="Save the current mods as a set"
		onclose={() => {
			namingSet = false;
			replaceName = '';
		}}
	>
		<p>
			The set holds every installed mod and whether it is on or off right now. A profile can
			be started with it from the Profiles page.
		</p>
		<label>
			Name
			<input type="text" aria-label="Set name" bind:value={setName} />
		</label>
		{#if replacePrompt}
			<p class="warn-text">A set named "{replaceName}" already exists. Replace its mods?</p>
		{/if}

		{#snippet actions()}
			<button
				type="button"
				class="btn-primary"
				disabled={savingSet || setName.trim() === ''}
				onclick={() => void saveAsSet()}
			>
				{savingSet ? 'Saving…' : replacePrompt ? 'Replace' : 'Save'}
			</button>
		{/snippet}
	</Dialog>
{/if}

<style>
	.controls {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		margin-bottom: var(--space-4);
	}

	.warnings {
		margin-bottom: var(--space-4);
		overflow-wrap: anywhere;
	}

	.links {
		display: flex;
		align-items: center;
		gap: var(--space-3);
		margin-bottom: var(--space-4);
	}

	.sets {
		display: flex;
		align-items: center;
		gap: var(--space-3);
	}

	label {
		display: flex;
		align-items: center;
		gap: var(--space-2);
	}
</style>
