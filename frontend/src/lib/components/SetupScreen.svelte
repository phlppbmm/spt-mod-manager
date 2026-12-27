<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { open } from '@tauri-apps/plugin-dialog';
	import { openUrl } from '@tauri-apps/plugin-opener';
	import {
		adoptMod,
		initGameDir,
		type InitResult,
		type NotAdoptedMod
	} from '$lib/api/client';
	import { ApiError } from '$lib/api/transport';
	import NewInstallation from '$lib/components/NewInstallation.svelte';
	import { gitMissingHint, type GitMissingHint } from '$lib/githint';
	import {
		beginRun,
		changesMods,
		getOperations,
		reportChange,
		subscribeOperations
	} from '$lib/operations';
	import { getCreation } from '$lib/newinstallation';
	import { runBulk, type BulkFailure, type BulkProgress } from '$lib/selection';

	interface Props {
		initialPath: string;
		/** `adopted` says whether the setup took over at least one mod. */
		onready: (path: string, adopted: boolean) => void;
	}

	let { initialPath, onready }: Props = $props();

	const SPT_VERSION_UNKNOWN = 'SPT_VERSION_UNKNOWN';

	let path = $state(untrack(() => initialPath));
	let busy = $state(false);
	let error = $state('');
	let gitHint: GitMissingHint | null = $state(null);
	let candidates: string[] = $state([]);
	let refused: NotAdoptedMod[] = $state([]);
	let warnings: string[] = $state([]);
	let found = $state(false);
	let adopted: string[] = $state([]);
	let gameDir = $state('');
	let progress: BulkProgress | null = $state(null);
	let failures: BulkFailure[] = $state([]);
	let picking = $state(false);
	let sptVersion = $state('');
	let needsVersion = $state(false);
	let changing = $state(changesMods(getOperations()));

	let creating = $state(getCreation().phase !== 'idle');

	let mounted = true;

	onMount(() => {
		const stopOperations = subscribeOperations((operations) => {
			changing = changesMods(operations);
		});
		return () => {
			mounted = false;
			stopOperations();
		};
	});

	/** A screen that was left must not bring its folder back over one chosen since. */
	function handOn(folder: string, adoptedAny: boolean): void {
		if (mounted) {
			onready(folder, adoptedAny);
		}
	}

	async function pickFolder(): Promise<void> {
		picking = true;
		clearError();
		try {
			const picked = await open({ directory: true, multiple: false });
			if (picked === null || !mounted) {
				return;
			}
			path = picked;
			await validate();
		} catch (cause) {
			report(cause);
		} finally {
			picking = false;
		}
	}

	async function validate(): Promise<void> {
		busy = true;
		clearError();
		try {
			const result: InitResult = await initGameDir(path.trim(), false, versionAnswer());
			needsVersion = false;
			gameDir = result.game_dir;
			candidates = result.pre_existing_mods;
			refused = result.not_adopted;
			warnings = result.warnings;
			found = candidates.length + refused.length + warnings.length > 0;
			if (!found) {
				handOn(gameDir, false);
				return;
			}
			adopted = [...result.pre_existing_mods];
		} catch (cause) {
			if (cause instanceof ApiError && cause.code === 'ALREADY_INITIALIZED') {
				// Setup already ran for this directory — proceed straight in.
				handOn(path.trim(), false);
				return;
			} else if (cause instanceof ApiError && cause.code === SPT_VERSION_UNKNOWN) {
				needsVersion = true;
				error = 'The SPT version cannot be detected. Enter it and continue.';
			} else {
				report(cause);
			}
		} finally {
			busy = false;
		}
	}

	async function confirmAdoption(): Promise<void> {
		const finish = beginRun();
		if (finish === null) {
			return;
		}
		busy = true;
		const result = await runBulk(
			adopted,
			(target) => adoptMod(gameDir, target),
			(step) => (progress = step)
		);
		busy = false;
		progress = null;
		failures = result.failed;
		finish();
		reportChange(gameDir);
		if (failures.length === 0) {
			handOn(gameDir, adopted.length > 0);
		}
	}

	function toggle(name: string, checked: boolean): void {
		adopted = checked ? [...adopted, name] : adopted.filter((entry) => entry !== name);
	}

	function versionAnswer(): string | null {
		return sptVersion.trim() === '' ? null : sptVersion.trim();
	}

	function messageOf(cause: unknown): string {
		if (cause instanceof ApiError) {
			return cause.message;
		}
		return cause instanceof Error ? cause.message : String(cause);
	}

	function createNew(): void {
		clearError();
		creating = true;
	}

	function clearError(): void {
		error = '';
		gitHint = null;
	}

	function report(cause: unknown): void {
		error = messageOf(cause);
		gitHint = cause instanceof ApiError ? gitMissingHint(cause.code) : null;
	}
</script>

{#snippet leftAlone()}
	{#each warnings as warning, index (index)}
		<p class="warn-text">{warning}</p>
	{/each}
	{#if refused.length > 0}
		<p class="muted">sptmod cannot manage these mods. They stay in the folder as they are.</p>
		<ul class="candidates panel">
			{#each refused as mod, index (index)}
				<li class="panel-row failure">
					<span>{mod.path}</span>
					<span class="error-text">{mod.reason}</span>
				</li>
			{/each}
		</ul>
	{/if}
{/snippet}

<section class="setup-card panel">
	<h1>{creating ? 'Create a new SPT installation' : 'Set up sptmod'}</h1>

	{#if creating}
		<NewInstallation
			onopen={(folder) => onready(folder, false)}
			onclose={() => (creating = false)}
		/>
	{:else if !found}
		<p class="muted">Enter the folder your SPT installation lives in. sptmod validates it.</p>
		<p class="muted">
			Setup records the folder as it is right now. That is the state you can go back to later;
			nothing earlier can be restored.
		</p>
		<form
			onsubmit={(event) => {
				event.preventDefault();
				void validate();
			}}
		>
			<input
				type="text"
				bind:value={path}
				placeholder="/home/you/SPT"
				aria-label="SPT installation folder"
				disabled={busy}
			/>
			<button type="button" disabled={busy || picking} onclick={() => void pickFolder()}>
				{picking ? 'Opening…' : 'Browse…'}
			</button>
			{#if needsVersion}
				<input
					type="text"
					bind:value={sptVersion}
					placeholder="4.1.2"
					aria-label="SPT version"
					disabled={busy}
				/>
			{/if}
			<button
				type="submit"
				class="btn-primary"
				disabled={busy || path.trim() === '' || (needsVersion && sptVersion.trim() === '')}
			>
				{busy ? 'Checking…' : 'Continue'}
			</button>
		</form>
		<p class="muted">No SPT yet? sptmod can create it from your own Escape from Tarkov.</p>
		<div class="row">
			<button type="button" disabled={busy || picking} onclick={createNew}>
				Create a new SPT installation…
			</button>
		</div>
	{:else if failures.length > 0}
		<p class="muted">
			These mods could not be adopted. They stay in the folder as they are, and you can try
			again on the Mods page.
		</p>
		<ul class="candidates panel">
			{#each failures as failure, index (index)}
				<li class="panel-row failure">
					<span>{failure.name}</span>
					<span class="error-text">{failure.message}</span>
				</li>
			{/each}
		</ul>
		<div class="row">
			<button
				type="button"
				class="btn-primary"
				onclick={() => onready(gameDir, adopted.length > failures.length)}
			>
				Continue
			</button>
		</div>
	{:else if candidates.length === 0}
		{@render leftAlone()}
		<div class="row">
			<button type="button" class="btn-primary" onclick={() => onready(gameDir, false)}>
				Continue
			</button>
		</div>
	{:else}
		{@render leftAlone()}
		<p class="muted">
			These mods are already installed in the folder. Adopt them so sptmod can track, update and
			remove them.
		</p>
		<ul class="candidates panel">
			{#each candidates as name, index (index)}
				<li class="panel-row">
					<label>
						<input
							type="checkbox"
							checked={adopted.includes(name)}
							disabled={busy}
							onchange={(event) => toggle(name, event.currentTarget.checked)}
						/>
						{name}
					</label>
				</li>
			{/each}
		</ul>
		<div class="row">
			<button
				type="button"
				class="btn-primary"
				disabled={busy || changing}
				title={changing && !busy ? 'Mods of another folder are still being changed.' : undefined}
				onclick={() => void confirmAdoption()}
			>
				{progress === null
					? `Adopt ${adopted.length} of ${candidates.length} and finish`
					: `Adopting ${progress.index} of ${progress.total}…`}
			</button>
			<button type="button" disabled={busy} onclick={() => (found = false)}>Back</button>
		</div>
	{/if}

	{#if error !== ''}
		<p class="error-text">{error}</p>
		{#if gitHint !== null}
			{@const hint = gitHint}
			<div class="row">
				<button type="button" class="btn-primary" onclick={() => void openUrl(hint.url)}>
					{hint.label}
				</button>
			</div>
		{/if}
	{/if}
</section>

<style>
	.setup-card {
		display: flex;
		flex-direction: column;
		gap: var(--space-4);
		max-width: 34rem;
		margin: var(--space-10) auto;
		padding: var(--space-6);
	}

	p {
		margin: 0;
	}

	form {
		display: flex;
		gap: var(--space-2);
	}

	input[type='text'] {
		flex: 1;
	}

	.candidates {
		list-style: none;
		padding: 0;
		margin: 0;
		max-height: 40vh;
		overflow: auto;
	}

	.candidates label {
		display: flex;
		align-items: center;
		gap: var(--space-2);
		padding: var(--space-2) var(--space-3);
		cursor: pointer;
	}

	.failure {
		display: flex;
		flex-direction: column;
		padding: var(--space-2) var(--space-3);
		overflow-wrap: anywhere;
	}

	.row {
		display: flex;
		gap: var(--space-2);
	}
</style>
