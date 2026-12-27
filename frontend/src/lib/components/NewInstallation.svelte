<script lang="ts">
	import { onMount } from 'svelte';
	import { open } from '@tauri-apps/plugin-dialog';
	import { openUrl } from '@tauri-apps/plugin-opener';
	import {
		findLiveClients,
		listInstallableReleases,
		planNewInstallation,
		type InstallableRelease,
		type InstallationVerdict,
		type LiveClient,
		type NewInstallationPlan
	} from '$lib/api/client';
	import { gitMissingHint } from '$lib/githint';
	import {
		cancelCreation,
		dismissCreation,
		formatSize,
		getCreation,
		messageOf,
		preferredGame,
		startCreation,
		stepStates,
		subscribeCreation,
		type Choice,
		type Creation
	} from '$lib/newinstallation';

	interface Props {
		/** The player wants to use the finished installation in `path`. */
		onopen: (path: string) => void;
		/** The player leaves this screen; a run that is going goes on. */
		onclose: () => void;
	}

	let { onopen, onclose }: Props = $props();

	interface Game {
		client: LiveClient;
		verdict: InstallationVerdict | null;
		message: string;
		failed: boolean;
	}

	const VERDICTS: Record<InstallationVerdict, { label: string; badge: string }> = {
		fits: { label: 'Fits', badge: 'badge-success' },
		newer: { label: 'Newer', badge: 'badge-warn' },
		too_old: { label: 'Too old', badge: 'badge-warn' }
	};

	const uid = $props.id();

	let creation: Creation = $state.raw(getCreation());
	let games: Game[] = $state([]);
	let releases: InstallableRelease[] = $state([]);
	let version = $state('');
	let source = $state('');
	let target = $state('');
	let searching = $state(false);
	let picking = $state(false);
	let planning = $state(false);
	let searchError = $state('');
	let pickError = $state('');
	let targetError = $state('');
	let planned: { choice: Choice; plan: NewInstallationPlan } | null = $state.raw(null);

	// Only the answers to the latest question count.
	let judgeRound = 0;
	let planRound = 0;

	onMount(() => {
		const stop = subscribeCreation((value) => (creation = value));
		if (creation.phase === 'idle') {
			void search();
		}
		return stop;
	});

	async function search(): Promise<void> {
		searching = true;
		searchError = '';
		pickError = '';
		try {
			const [clients, available] = await Promise.all([
				findLiveClients(),
				listInstallableReleases()
			]);
			releases = available;
			if (available.length === 0) {
				searchError = 'There is no SPT version that can be installed right now.';
				return;
			}
			if (!available.some((release) => release.spt_version === version)) {
				version = available[0].spt_version;
			}
			games = clients.map(unjudged);
			if (source !== '' && !isListed(source)) {
				await addAgain(source);
			}
			void judgeAll();
		} catch (cause) {
			searchError = messageOf(cause);
		} finally {
			searching = false;
		}
	}

	/** A game picked by hand earlier may be gone; the games that were found still count. */
	async function addAgain(path: string): Promise<void> {
		try {
			await add(path);
		} catch (cause) {
			pickError = messageOf(cause);
		}
	}

	function unjudged(client: LiveClient): Game {
		return { client, verdict: null, message: '', failed: false };
	}

	function isListed(path: string): boolean {
		return games.some((game) => game.client.path === path);
	}

	async function judgeAll(): Promise<void> {
		const round = ++judgeRound;
		const judged = await Promise.all(
			games.map(async ({ client }): Promise<Game> => {
				try {
					const { verdict, message } = await planNewInstallation(client.path, null, version);
					return { client, verdict, message, failed: false };
				} catch (cause) {
					return { client, verdict: null, message: messageOf(cause), failed: true };
				}
			})
		);
		if (round !== judgeRound) {
			return;
		}
		// A game picked by hand meanwhile is judged already and stays.
		games = games.map(
			(game) => judged.find(({ client }) => client.path === game.client.path) ?? game
		);
		if (!isListed(source)) {
			source = preferredGame(
				games.map(({ client, verdict }) => ({ path: client.path, verdict }))
			);
		}
		await refreshPlan();
	}

	/** Lists the game in `path`, unless it is there already, and selects it. */
	async function add(path: string): Promise<void> {
		const { source: client, verdict, message } = await planNewInstallation(path, null, version);
		if (!isListed(client.path)) {
			games = [...games, { client, verdict, message, failed: false }];
		}
		source = client.path;
	}

	async function pickGame(): Promise<void> {
		picking = true;
		pickError = '';
		try {
			const picked = await open({ directory: true, multiple: false });
			if (picked !== null) {
				await add(picked);
				await refreshPlan();
			}
		} catch (cause) {
			pickError = messageOf(cause);
		} finally {
			picking = false;
		}
	}

	async function pickTarget(): Promise<void> {
		picking = true;
		targetError = '';
		try {
			const picked = await open({ directory: true, multiple: false });
			if (picked !== null) {
				target = picked;
				void refreshPlan();
			}
		} catch (cause) {
			targetError = messageOf(cause);
		} finally {
			picking = false;
		}
	}

	function changeVersion(value: string): void {
		version = value;
		forgetPlan();
		games = games.map((game) => unjudged(game.client));
		void judgeAll();
	}

	function changeGame(path: string): void {
		source = path;
		void refreshPlan();
	}

	function forgetPlan(): void {
		planRound += 1;
		planned = null;
		planning = false;
		targetError = '';
	}

	async function refreshPlan(): Promise<void> {
		forgetPlan();
		const choice: Choice = { source, target: target.trim(), sptVersion: version };
		if (choice.source === '' || choice.target === '') {
			return;
		}
		const round = planRound;
		planning = true;
		try {
			const plan = await planNewInstallation(choice.source, choice.target, choice.sptVersion);
			if (round === planRound) {
				planned = { choice, plan };
			}
		} catch (cause) {
			if (round === planRound) {
				targetError = messageOf(cause);
			}
		} finally {
			if (round === planRound) {
				planning = false;
			}
		}
	}

	function start(): void {
		if (planned !== null) {
			void startCreation(planned.choice, planned.plan.steps);
		}
	}

	function changeChoices(choice: Choice): void {
		source = choice.source;
		target = choice.target;
		version = choice.sptVersion;
		dismissCreation();
		void search();
	}

	function openFinished(path: string): void {
		dismissCreation();
		onopen(path);
	}

	function close(): void {
		dismissCreation();
		onclose();
	}
</script>

{#snippet choices()}
	<fieldset>
		<legend>Your Escape from Tarkov</legend>
		{#if searching && games.length === 0}
			<p class="note">Looking for your game…</p>
		{:else if games.length === 0 && searchError === ''}
			<p>
				No Escape from Tarkov was found on this computer. A new installation is made from your
				own game, and sptmod cannot download it. Install Escape from Tarkov first, or choose its
				folder if it is already installed.
			</p>
		{/if}
		{#each games as game (game.client.path)}
			<label class="game panel">
				<input
					type="radio"
					name="{uid}-game"
					checked={source === game.client.path}
					onchange={() => changeGame(game.client.path)}
				/>
				<span class="details">
					<span class="line">
						<strong>
							{game.client.origin === 'chosen' ? 'Chosen by you' : game.client.origin}
						</strong>
						<span class="note">
							Version {game.client.version}, {formatSize(game.client.size)}
						</span>
						{#if game.verdict !== null}
							<span class="badge {VERDICTS[game.verdict].badge}">
								{VERDICTS[game.verdict].label}
							</span>
						{/if}
					</span>
					<code>{game.client.path}</code>
					{#if game.message !== ''}
						<span class={game.failed ? 'error-text' : 'note'}>{game.message}</span>
					{:else}
						<span class="note">Checking whether it fits…</span>
					{/if}
				</span>
			</label>
		{/each}
		{#if searchError !== ''}
			<p class="error-text" role="alert">{searchError}</p>
		{/if}
		{#if pickError !== ''}
			<p class="error-text" role="alert">{pickError}</p>
		{/if}
		<div class="row">
			<button
				type="button"
				disabled={searching || picking || releases.length === 0}
				onclick={() => void pickGame()}
			>
				Choose its folder…
			</button>
			<button type="button" disabled={searching || picking} onclick={() => void search()}>
				Search again
			</button>
		</div>
	</fieldset>

	{#if games.length > 0 && releases.length > 0}
		<div class="field">
			<label for="{uid}-version">SPT version</label>
			<select
				id="{uid}-version"
				value={version}
				disabled={searching || picking}
				onchange={(event) => changeVersion(event.currentTarget.value)}
			>
				{#each releases as release, index (release.spt_version)}
					<option value={release.spt_version}>
						{release.spt_version}{index === 0 ? ' (newest)' : ''}
					</option>
				{/each}
			</select>
		</div>

		<div class="field">
			<label for="{uid}-target">Folder for the new installation</label>
			<div class="row">
				<input
					id="{uid}-target"
					type="text"
					bind:value={target}
					aria-describedby="{uid}-target-note"
					oninput={forgetPlan}
					onchange={() => void refreshPlan()}
				/>
				<button type="button" disabled={picking} onclick={() => void pickTarget()}>
					Browse…
				</button>
			</div>
			<p class="note" id="{uid}-target-note">
				Choose a new or empty folder. To continue an unfinished installation, choose its folder.
			</p>
			{#if targetError !== ''}
				<p class="error-text" role="alert">{targetError}</p>
			{/if}
		</div>
	{/if}

	{#if planning}
		<p class="note">Checking the folder…</p>
	{:else if planned !== null}
		{@const plan = planned.plan}
		<section class="overview" aria-labelledby="{uid}-overview">
			<h3 id="{uid}-overview">What will happen</h3>
			<ol>
				{#each plan.steps as step (step.name)}
					<li>
						{step.title}
						{#if step.size > 0}<span class="note">about {formatSize(step.size)}</span>{/if}
					</li>
				{/each}
			</ol>
			<dl>
				<dt>Download</dt>
				<dd>{plan.download_size > 0 ? `about ${formatSize(plan.download_size)}` : 'nothing'}</dd>
				<dt>Space needed</dt>
				<dd>about {formatSize(plan.needed_space)}</dd>
				<dt>Space free</dt>
				<dd>{formatSize(plan.free_space)}</dd>
			</dl>
			{#if plan.shares_data}
				<p class="note">
					The copy shares its data with your game on this disk, so it takes no extra room.
				</p>
			{/if}
			{#each plan.warnings as warning, index (index)}
				<p class="warn-text">{warning}</p>
			{/each}
			{#if plan.problem !== ''}
				<p class={plan.ready ? 'warn-text' : 'error-text'}>{plan.problem}</p>
			{/if}
		</section>
	{/if}

	<div class="row">
		{#if games.length > 0}
			<button
				type="button"
				class="btn-primary"
				disabled={planned === null || !planned.plan.ready}
				onclick={start}
			>
				{planned?.plan.continues ? 'Continue' : 'Create'}
			</button>
		{/if}
		<button type="button" onclick={close}>Back</button>
	</div>
{/snippet}

<div class="new-installation">
	{#if creation.phase === 'idle'}
		<p class="muted">
			sptmod copies your own Escape from Tarkov into a folder of its own and sets up SPT there.
			Your game is only read. An SPT installation you already have is not touched: it stays
			exactly as it is, with its mods and profiles.
		</p>
		{@render choices()}
	{:else if creation.phase === 'running'}
		{@const run = creation}
		{@const states = stepStates(run.steps, run.step)}
		<p>Creating SPT {run.choice.sptVersion} in <code>{run.choice.target}</code></p>
		<ol>
			{#each run.steps as step, index (step.name)}
				<li
					class:muted={states[index] === 'waiting'}
					class:current={states[index] === 'current'}
					aria-current={states[index] === 'current' ? 'step' : undefined}
				>
					<span>{step.title}</span>
					{#if states[index] === 'done'}<span class="note">Done</span>{/if}
				</li>
			{/each}
		</ol>
		<div class="progress">
			<progress
				max="100"
				value={run.progress?.percent ?? 0}
				aria-label="Progress of the new installation"
			></progress>
			<span class="note">
				{run.progress === null
					? 'Starting…'
					: `${Math.round(run.progress.percent)}% — ${run.progress.message}`}
			</span>
		</div>
		{#if run.note !== ''}
			<p class={run.cancelling ? 'note' : 'error-text'} role="status">{run.note}</p>
		{/if}
		<div class="row">
			<button type="button" disabled={run.cancelling} onclick={() => void cancelCreation()}>
				{run.cancelling ? 'Cancelling…' : 'Cancel'}
			</button>
			<button type="button" onclick={onclose}>Leave it running</button>
		</div>
		<p class="note">
			You can leave this screen while sptmod stays open. The settings show how far it is.
		</p>
	{:else if creation.phase === 'done'}
		{@const result = creation.result}
		<p>SPT {result.spt_version} is ready in <code>{result.game_dir}</code></p>
		{#each result.warnings as warning, index (index)}
			<p class="warn-text">{warning}</p>
		{/each}
		<div class="row">
			<button type="button" class="btn-primary" onclick={() => openFinished(result.game_dir)}>
				Open the new installation
			</button>
			<button type="button" onclick={close}>Not now</button>
		</div>
	{:else}
		{@const stopped = creation}
		{@const hint = gitMissingHint(stopped.code)}
		{#if stopped.cancelled}
			<p role="status">{stopped.message}</p>
		{:else}
			<p class="error-text" role="alert">{stopped.message}</p>
		{/if}
		<p class="note">
			What is already there is kept in <code>{stopped.choice.target}</code>. Continue now, or later
			by choosing the same folder again.
		</p>
		{#if hint !== null}
			<div class="row">
				<button type="button" onclick={() => void openUrl(hint.url)}>{hint.label}</button>
			</div>
		{/if}
		<div class="row">
			<button
				type="button"
				class="btn-primary"
				onclick={() => void startCreation(stopped.choice, stopped.steps)}
			>
				Continue
			</button>
			<button type="button" onclick={() => changeChoices(stopped.choice)}>
				Change the choices
			</button>
			<button type="button" onclick={close}>Back</button>
		</div>
	{/if}
</div>

<style>
	.new-installation,
	fieldset,
	.field,
	.overview,
	.progress {
		display: flex;
		flex-direction: column;
		gap: var(--space-3);
		min-width: 0;
	}

	.new-installation {
		gap: var(--space-5);
		overflow-wrap: anywhere;
	}

	fieldset {
		margin: 0;
		padding: 0;
		border: none;
	}

	legend {
		padding: 0 0 var(--space-2);
	}

	legend,
	.field > label,
	.current {
		font-weight: var(--weight-semibold);
	}

	.field,
	.progress {
		gap: var(--space-2);
	}

	p,
	dl,
	dd,
	ol {
		margin: 0;
	}

	ol {
		padding-left: var(--space-5);
	}

	dl {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: var(--space-1) var(--space-4);
	}

	dt {
		color: var(--color-text-muted);
	}

	.game {
		display: flex;
		align-items: flex-start;
		gap: var(--space-3);
		padding: var(--space-3);
		cursor: pointer;
	}

	.game input {
		flex: none;
		accent-color: var(--color-accent);
	}

	.details {
		display: flex;
		flex: 1;
		flex-direction: column;
		gap: var(--space-1);
		min-width: 0;
	}

	.line,
	.row {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2);
	}

	.row input {
		flex: 1;
		min-width: 0;
	}

	progress {
		width: 100%;
	}
</style>
