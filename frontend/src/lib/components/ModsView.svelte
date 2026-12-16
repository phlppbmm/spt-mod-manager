<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import Dialog from './Dialog.svelte';
	import FilterBar from './FilterBar.svelte';
	import ModTable from './ModTable.svelte';
	import QuickTabs from './QuickTabs.svelte';
	import SelectionBar from './SelectionBar.svelte';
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
		updateMod,
		type CatalogEntry,
		type ManualMod,
		type ModInfo,
		type ModType
	} from '$lib/api/client';
	import {
		categoriesOf,
		chipCounts,
		filterEntries,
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
	import { findSet } from '$lib/modsets';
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
	import { warningMessages } from '$lib/warnings';

	interface Props {
		path: string;
		refreshKey: number;
		locked: boolean;
		sptVersion: string | null;
		onbusy: (busy: boolean) => void;
		onupdatable: (targets: UpdateTarget[]) => void;
	}

	let { path, refreshKey, locked, sptVersion, onbusy, onupdatable }: Props = $props();

	const busyIds = new Set<number>();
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
	let loading = $state(false);
	let error = $state('');
	let bulkError = $state('');
	let warnings: string[] = $state([]);
	let bulkBusy = $state(false);
	let bulkProgress: BulkProgress | null = $state(null);
	let selected = $state(new Set<number>());
	let setName = $state('');
	let namingSet = $state(false);
	let savingSet = $state(false);
	let setNote = $state('');
	let setError = $state('');
	let replaceName = $state('');
	let reload = $state(0);
	let requestId = 0;
	let releaseRequestId = 0;
	let unmanagedRequestId = 0;
	let seenMutations: string | null = null;
	let now = $state(Date.now());

	let replacePrompt = $derived(
		replaceName !== '' && replaceName.toLowerCase() === setName.trim().toLowerCase()
	);
	let disabledNames = $derived(
		new Set(
			mods.filter((mod) => mod.state === 'disabled').map((mod) => mod.name.toLowerCase())
		)
	);
	let installedByName = $derived(
		new Map(mods.map((mod) => [mod.name.toLowerCase(), mod] as const))
	);
	// The trailer name comes from the mod's own package.json and often differs
	// from the Forge display name, so the Forge id is the reliable link.
	let installedByForgeId = $derived(
		new Map(
			mods
				.filter((mod) => mod.forge_id !== '')
				.map((mod) => [mod.forge_id, mod] as const)
		)
	);
	let modTypes = $derived.by(() => {
		const types = new Map<number, ModType>();
		for (const mod of mods) {
			const forgeId = Number(mod.forge_id);
			if (mod.forge_id !== '' && Number.isFinite(forgeId)) {
				types.set(forgeId, mod.mod_type);
			}
		}
		// A mod the player installed themselves has no Forge id; its row is
		// keyed by the id the backend gave the entry, so the type is linked
		// through the entry instead.
		for (const entry of entries) {
			const own = entry.local ? installedByName.get(entry.mod.name.toLowerCase()) : undefined;
			if (own !== undefined) {
				types.set(entry.mod.id, own.mod_type);
			}
		}
		return types;
	});
	let favoriteIds = $derived(new Set(favorites));
	let sort = $state<ModSort | null>(null);
	let filter = $derived<ModFilter>({ chips, category, search, sptVersion: judgedVersion });
	let context = $derived<FilterContext>({
		favorites: favoriteIds,
		disabled: disabledNames,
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
				name: installedFor(entry)?.name ?? entry.mod.name,
				state: rowState(entry, disabledNames)
			}))
	);
	let actions = $derived(bulkActions(selectedTargets));

	onMount(() => {
		setSearchEnabled(true);
		setSubNav([], null);
		const unsubscribeFilter = subscribeFilter(adopt);
		return () => {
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

	function installedFor(entry: CatalogEntry): ModInfo | null {
		return (
			installedByForgeId.get(String(entry.mod.id)) ??
			installedByName.get(entry.mod.name.toLowerCase()) ??
			null
		);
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
		// Any mutating action bumps `reload` (mod rows) or `refreshKey` (page
		// level), so the cached views for this game directory are stale then.
		const mutations = `${refreshKey}:${reload}`;
		if (seenMutations !== null && seenMutations !== mutations) {
			invalidate(path);
		}
		seenMutations = mutations;
		void load(path, refreshKey, reload, judgedVersion);
	});

	// Runs after the effect above, which drops the cached status once it is stale.
	$effect(() => {
		void loadUnmanaged(path, refreshKey, reload);
	});

	$effect(() => {
		const gameDir = path;
		untrack(() => void loadInstallable(gameDir));
	});

	async function loadUnmanaged(
		gameDir: string,
		_refreshKey: number,
		_reload: number
	): Promise<void> {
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
			}
		} catch (cause) {
			if (request === unmanagedRequestId) {
				unmanagedError = cause instanceof Error ? cause.message : String(cause);
			}
		}
	}

	function onAdopted(target: string): void {
		unmanaged = unmanaged.filter((mod) => mod.path !== target);
		reload += 1;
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

	async function load(
		gameDir: string,
		_refreshKey: number,
		_reload: number,
		sptVersion: string | undefined
	): Promise<void> {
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

	function onRowBusy(modId: number, busy: boolean): void {
		if (busy) {
			busyIds.add(modId);
		} else {
			busyIds.delete(modId);
		}
		onbusy(busyIds.size > 0);
	}

	function runOne(id: BulkActionId, name: string): Promise<unknown> {
		if (id === 'enable') {
			return enableMod(path, name);
		}
		if (id === 'disable') {
			return disableMod(path, name);
		}
		return updateMod(path, name).then((result) => {
			warnings = [...warnings, ...warningMessages([result])];
		});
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
		bulkBusy = true;
		bulkError = '';
		warnings = [];
		onbusy(true);
		const result = await runBulk(
			action.names,
			(name) => runOne(id, name),
			(progress) => (bulkProgress = progress)
		);
		bulkBusy = false;
		bulkProgress = null;
		bulkError = result.failed
			.map((failure) => `${failure.name}: ${failure.message}`)
			.join(' · ');
		selected = new Set();
		reload += 1;
		onbusy(busyIds.size > 0);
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
			locked={locked || bulkBusy}
			onbusy={(busy) => onbusy(busy || busyIds.size > 0)}
			onadopted={onAdopted}
		/>
	{/if}

	{#if selected.size > 0}
		<SelectionBar
			count={selected.size}
			{actions}
			busy={bulkBusy}
			progress={bulkProgress}
			onrun={(id) => void runAction(id)}
			onclear={() => (selected = new Set())}
		/>
	{/if}

	<ModTable
		{path}
		{rows}
		{disabledNames}
		{installedByForgeId}
		{installedByName}
		locked={locked || bulkBusy}
		{favoriteIds}
		{selected}
		{sort}
		{loading}
		showInstalledColumns={showsInstalledColumns(quickTab)}
		onsort={toggleSort}
		onselect={(next) => (selected = next)}
		onfavorite={onFavorites}
		onchanged={() => (reload += 1)}
		onbusy={onRowBusy}
		onwarnings={(messages) => (warnings = messages)}
	/>
</section>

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
