<script module lang="ts">
	const autoSynced = new Set<string>();

	// The folder whose setup adopted mods and whose suggested Forge links were not shown yet. Kept
	// outside the page, because the first catalog sync may end after the player looked at another one.
	let linkReviewDir: string | null = $state(null);
</script>

<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import ModsView from '$lib/components/ModsView.svelte';
	import PageHeader from '$lib/components/PageHeader.svelte';
	import SetupScreen from '$lib/components/SetupScreen.svelte';
	import {
		launchStatus,
		status,
		syncCatalog,
		updateMod,
		type LaunchStatus,
		type StatusReport,
		type SyncCatalogResponse,
		type UpdateModResponse
	} from '$lib/api/client';
	import { ApiError, subscribe, type ProgressEvent } from '$lib/api/transport';
	import { forgetGameDir, loadGameDir, saveGameDir } from '$lib/gamedir';
	import { onIntents, takeIntents } from '$lib/intents';
	import { bannerText, isGameUp, nextPollDelay } from '$lib/launch';
	import {
		beginRun,
		beginSync,
		getOperations,
		onDataChanged,
		reportChange,
		subscribeOperations
	} from '$lib/operations';
	import { setGameDir } from '$lib/shellstate';
	import { runUpdates, summarize, type UpdateTarget } from '$lib/updateall';
	import { cached } from '$lib/viewcache';
	import { warningMessages } from '$lib/warnings';

	type Phase = 'checking' | 'setup' | 'ready' | 'unreachable';

	let phase: Phase = $state('checking');
	let path = $state('');
	let error = $state('');
	let sptVersion: string | null = $state(null);
	let syncProgress: ProgressEvent | null = $state(null);
	let syncNote = $state('');
	let syncNoteSuccess = $state(false);
	let syncing = $state(getOperations().syncing);
	let refreshKey = $state(0);
	let candidates: UpdateTarget[] = $state([]);
	let updatesChecked = $state(false);
	let updatingAll = $state(false);
	let updateProgress: ProgressEvent | null = $state(null);
	let updateName = $state('');
	let updateIndex = $state(0);
	let updateTotal = $state(0);
	// The bar's label carries what the step in progress reports -- megabytes and rate while
	// downloading -- so a long update visibly moves even where its percentage barely does.
	let updateLabel = $derived.by(() => {
		const label = `Updating ${updateName} (${updateIndex} of ${updateTotal})`;
		return updateProgress === null ? label : `${label} — ${updateProgress.message}`;
	});
	let rowsBusy = $state(false);
	let warnings: string[] = $state([]);
	let gameStatus: LaunchStatus | null = $state(null);
	let mounted = true;

	onMount(() => {
		const stopOperations = subscribeOperations((operations) => {
			syncing = operations.syncing;
		});
		const stopChanges = onDataChanged(() => (refreshKey += 1));
		void detect();
		const unsubscribe = onIntents(() => {
			if (phase === 'ready') {
				runIntents(updatesChecked);
			}
		});
		return () => {
			mounted = false;
			stopOperations();
			stopChanges();
			unsubscribe();
		};
	});

	$effect(() => {
		setGameDir(phase === 'ready' ? path : null);
	});

	// Asks for the game status while a folder is shown. Leaving the page or the folder ends the
	// loop, drops an answer still on its way and forgets the last one.
	$effect(() => {
		if (phase !== 'ready') {
			return;
		}
		const gameDir = path;
		let shown = true;
		let timer: ReturnType<typeof setTimeout> | undefined;
		async function poll(): Promise<void> {
			const answer = await launchStatus(gameDir).catch(() => null);
			if (shown) {
				gameStatus = answer;
				timer = setTimeout(() => void poll(), nextPollDelay(answer));
			}
		}
		void poll();
		return () => {
			shown = false;
			clearTimeout(timer);
			gameStatus = null;
		};
	});

	// Requests made from another page arrive before the game directory is
	// known, and "Update all" before the rows reported what is updatable, so
	// they wait until this page can carry them out.
	$effect(() => {
		const ready = phase === 'ready';
		const checked = updatesChecked;
		if (ready) {
			untrack(() => runIntents(checked));
		}
	});

	function runIntents(withUpdates: boolean): void {
		const intents = withUpdates
			? takeIntents(['sync', 'update-all', 'change-folder'])
			: takeIntents(['sync', 'change-folder']);
		for (const intent of intents) {
			if (intent.kind === 'sync') {
				void sync();
			} else if (intent.kind === 'update-all') {
				if (candidates.length > 0) {
					void updateAll();
				}
			} else {
				forgetGameDir();
				phase = 'setup';
			}
		}
	}

	function noteSptVersion(report: StatusReport): void {
		sptVersion = report.spt_version === '' ? null : report.spt_version;
	}

	async function detect(): Promise<void> {
		error = '';
		const stored = loadGameDir();
		if (stored === null) {
			phase = 'setup';
			return;
		}
		const view = cached(stored, 'status', [], () => status(stored));
		if (view.value !== undefined) {
			noteSptVersion(view.value);
			path = stored;
			phase = 'ready';
			void view
				.refresh()
				.then((report) => {
					if (isShown(stored)) {
						noteSptVersion(report);
					}
				})
				.catch((cause: unknown) => {
					if (
						isShown(stored) &&
						cause instanceof ApiError &&
						cause.code === 'NOT_A_GAME_DIR'
					) {
						forgetGameDir();
						phase = 'setup';
					}
				});
			autoSync(stored);
			return;
		}
		phase = 'checking';
		try {
			const report = await view.refresh();
			if (!mounted) {
				return;
			}
			noteSptVersion(report);
			path = stored;
			phase = 'ready';
			autoSync(stored);
		} catch (cause) {
			if (!mounted) {
				return;
			}
			if (cause instanceof ApiError && cause.code === 'NOT_A_GAME_DIR') {
				forgetGameDir();
				path = stored;
				phase = 'setup';
				return;
			}
			error = cause instanceof Error ? cause.message : String(cause);
			phase = 'unreachable';
		}
	}

	// Keep the catalog fresh once per game directory and app session; delta
	// syncs are cheap, but a sync on every tab switch is not.
	function autoSync(gameDir: string): void {
		if (!autoSynced.has(gameDir)) {
			void sync();
		}
	}

	function onReady(gameDir: string, adopted: boolean): void {
		saveGameDir(gameDir);
		linkReviewDir = adopted ? gameDir : null;
		candidates = [];
		updatesChecked = false;
		rowsBusy = false;
		syncNote = '';
		warnings = [];
		path = gameDir;
		phase = 'ready';
		autoSync(gameDir);
	}

	function isShown(gameDir: string): boolean {
		return mounted && phase === 'ready' && path === gameDir;
	}

	function syncSummary(result: SyncCatalogResponse): string {
		const parts: string[] = [];
		if (result.new_mods > 0) {
			parts.push(`${result.new_mods} new`);
		}
		if (result.updated_mods > 0) {
			parts.push(`${result.updated_mods} changed`);
		}
		const versions = result.new_versions + result.updated_versions;
		if (versions > 0) {
			parts.push(versions === 1 ? '1 version update' : `${versions} version updates`);
		}
		if (parts.length === 0) {
			return 'Catalog is up to date';
		}
		return `Catalog updated · ${parts.join(', ')}`;
	}

	async function sync(): Promise<void> {
		const finish = beginSync();
		if (finish === null) {
			return;
		}
		const gameDir = path;
		autoSynced.add(gameDir);
		syncNote = '';
		syncNoteSuccess = false;
		syncProgress = null;
		const operationId = crypto.randomUUID();
		let unsubscribe: (() => void) | undefined;
		try {
			unsubscribe = await subscribe(operationId, (event) => {
				syncProgress = event;
			});
			const result = await syncCatalog(gameDir, false, operationId);
			if (isShown(gameDir)) {
				syncNote = syncSummary(result);
				syncNoteSuccess = true;
			}
			reportChange(gameDir);
		} catch (cause) {
			if (isShown(gameDir)) {
				syncNote = cause instanceof Error ? cause.message : String(cause);
				syncNoteSuccess = false;
			}
		} finally {
			unsubscribe?.();
			syncProgress = null;
			finish();
		}
	}

	async function updateAll(): Promise<void> {
		const finish = beginRun();
		if (finish === null) {
			return;
		}
		const gameDir = path;
		const targets = candidates;
		const updated: UpdateModResponse[] = [];
		updatingAll = true;
		syncNote = '';
		syncNoteSuccess = false;
		try {
			const result = await runUpdates(targets, {
				update: async (name, operationId) =>
					updated.push(await updateOne(gameDir, name, operationId)),
				onProgress: (index, total, name) => {
					updateIndex = index;
					updateTotal = total;
					updateName = name;
					updateProgress = null;
				}
			});
			if (isShown(gameDir)) {
				candidates = targets.filter((target) =>
					result.failed.some((failure) => failure.name === target.name)
				);
				syncNote = summarize(result);
				warnings = warningMessages(updated);
			}
			reportChange(gameDir);
		} finally {
			updatingAll = false;
			updateName = '';
			finish();
		}
	}

	async function updateOne(
		gameDir: string,
		name: string,
		operationId: string
	): Promise<UpdateModResponse> {
		const unsubscribe = await subscribe(operationId, (event) => {
			updateProgress = event;
		});
		try {
			return await updateMod(gameDir, name, false, operationId);
		} finally {
			unsubscribe();
			updateProgress = null;
		}
	}
</script>

{#if phase === 'checking'}
	<p class="page-empty">Starting the sptmod backend…</p>
{:else if phase === 'unreachable'}
	<div class="page-empty">
		<p>{error}</p>
		<button type="button" onclick={() => void detect()}>Try again</button>
	</div>
{:else if phase === 'setup'}
	<SetupScreen initialPath={path} onready={onReady} />
{:else}
	{#if bannerText(gameStatus) !== ''}
		<p class="banner">{bannerText(gameStatus)}</p>
	{/if}
	<div class="page">
		<PageHeader title="Mods">
			{#snippet secondary()}
				<button
					type="button"
					class="btn-secondary"
					disabled={syncing || updatingAll}
					onclick={() => void sync()}
				>
					{syncing ? 'Syncing…' : 'Sync catalog'}
				</button>
			{/snippet}
			{#snippet primary()}
				<button
					type="button"
					class="btn-primary"
					disabled={syncing || updatingAll || rowsBusy || candidates.length === 0}
					title={updatesChecked && candidates.length === 0
						? 'Everything is up to date'
						: undefined}
					onclick={() => void updateAll()}
				>
					{updatingAll ? 'Updating…' : `Update all (${candidates.length})`}
				</button>
			{/snippet}
		</PageHeader>
		{#if syncing}
			<div class="page-status status-progress">
				<progress max="100" value={syncProgress?.percent ?? 0}></progress>
				<span
					>Updating the mod catalog…{#if syncProgress !== null}
						{Math.round(syncProgress.percent)}% — {syncProgress.message}
					{/if}</span
				>
			</div>
		{:else if updatingAll}
			<div class="page-status status-progress">
				<progress max="100" value={updateProgress?.percent ?? 0}></progress>
				<span>{updateLabel}</span>
			</div>
		{:else if syncNote !== ''}
			<p
				class="page-status note-line"
				class:success={syncNoteSuccess}
				class:failure={!syncNoteSuccess}
			>
				{syncNote}
			</p>
		{/if}
		<ModsView
			{path}
			{refreshKey}
			{sptVersion}
			locked={updatingAll || isGameUp(gameStatus)}
			updating={updatingAll}
			bind:warnings
			reviewLinks={linkReviewDir === path}
			onreviewed={() => (linkReviewDir = null)}
			onbusy={(busy) => (rowsBusy = busy)}
			onstatus={noteSptVersion}
			onupdatable={(targets) => {
				candidates = targets;
				updatesChecked = true;
			}}
		/>
	</div>
{/if}

<style>
	.page-empty p {
		margin: 0 0 var(--space-4);
	}

	.banner {
		margin: 0;
		padding: var(--space-2) var(--space-6);
		background: var(--color-warn-soft);
		color: var(--color-warn);
		border-bottom: 1px solid var(--color-warn-border);
		font-size: var(--text-base);
	}

	.page-status {
		margin-bottom: var(--space-4);
	}

	.status-progress {
		display: flex;
		flex-direction: column;
		gap: var(--space-1);
	}

	.status-progress progress {
		width: 100%;
	}

	.status-progress span {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}

	.note-line {
		margin: 0 0 var(--space-4);
		padding: var(--space-2) var(--space-3);
		border-radius: var(--radius-md);
	}

	.note-line.success {
		background: var(--color-success-soft);
		color: var(--color-success);
	}

	.note-line.failure {
		background: var(--color-danger-soft);
		color: var(--color-danger);
	}
</style>
