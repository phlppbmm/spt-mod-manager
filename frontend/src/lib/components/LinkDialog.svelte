<script lang="ts">
	import { untrack } from 'svelte';
	import Dialog from './Dialog.svelte';
	import { linkMods, unlinkMod, type CatalogEntry, type LinkSuggestion } from '$lib/api/client';
	import {
		allClearSelected,
		clearCount,
		linkButtonText,
		linksOf,
		optionsOf,
		reasonText,
		searchForgeMods,
		selectClear,
		toggleChoice,
		toggleClear,
		versionText,
		type LinkChoices
	} from '$lib/forgelinks';
	import { beginRun, reportChange } from '$lib/operations';

	interface Props {
		path: string;
		/** The mods to show. Later changes are ignored, so nothing moves under the player's choices. */
		suggestions: LinkSuggestion[];
		/** The mod the dialog was opened for from its row; its search is open from the start. */
		target: string | null;
		entries: CatalogEntry[];
		locked: boolean;
		/** Mods are being linked or declined from here. */
		busy: boolean;
		/** These mods were linked or declined and need no suggestion anymore. */
		onsettled: (gameDir: string, names: string[]) => void;
		onclose: () => void;
	}

	let {
		path,
		suggestions,
		target,
		entries,
		locked,
		busy = $bindable(),
		onsettled,
		onclose
	}: Props = $props();

	let shown = $state.raw(untrack(() => suggestions));
	let choices = $state.raw<LinkChoices>(untrack(() => selectClear(suggestions, new Map())));
	let picks = $state.raw<ReadonlyMap<string, CatalogEntry>>(new Map());
	let searching = $state(untrack(() => target));
	let search = $state('');
	let linking = $state(false);
	let error = $state('');

	let links = $derived(linksOf(shown, choices));
	let results = $derived(searchForgeMods(entries, search));

	/** Whether the change went through. */
	async function run(
		names: string[],
		change: (gameDir: string) => Promise<unknown>
	): Promise<boolean> {
		const finish = beginRun();
		if (finish === null) {
			return false;
		}
		const gameDir = path;
		busy = true;
		error = '';
		try {
			await change(gameDir);
			shown = shown.filter((suggestion) => !names.includes(suggestion.name));
			onsettled(gameDir, names);
			reportChange(gameDir);
			return true;
		} catch (cause) {
			error = cause instanceof Error ? cause.message : String(cause);
			return false;
		} finally {
			busy = false;
			finish();
		}
	}

	async function link(): Promise<void> {
		const chosen = links;
		linking = true;
		const linked = await run(
			chosen.map(({ name }) => name),
			(gameDir) => linkMods(gameDir, chosen)
		);
		linking = false;
		if (linked) {
			onclose();
		}
	}

	async function decline(name: string): Promise<void> {
		await run([name], (gameDir) => unlinkMod(gameDir, name));
		if (shown.length === 0) {
			onclose();
		}
	}

	function toggleSearch(name: string): void {
		searching = searching === name ? null : name;
		search = '';
	}

	function pick(name: string, entry: CatalogEntry): void {
		picks = new Map(picks).set(name, entry);
		choices = new Map(choices).set(name, entry.mod.id);
		searching = null;
		search = '';
	}
</script>

<Dialog
	title={target === null ? 'Link mods to the Forge' : `Link ${target} to a Forge mod`}
	onclose={() => {
		if (!busy) {
			onclose();
		}
	}}
>
	<p>
		Linked mods get updates from the Forge. Linking changes no files, but a later update replaces
		the mod's files with the Forge version. Leave mods you changed yourself unlinked.
	</p>
	{#if clearCount(shown) > 1}
		<button
			type="button"
			class="btn-sm"
			disabled={locked}
			onclick={() => (choices = toggleClear(shown, choices))}
		>
			{allClearSelected(shown, choices) ? 'Unselect all clear matches' : 'Select all clear matches'}
		</button>
	{/if}
	<ul class="panel mods">
		{#each shown as suggestion (suggestion.name)}
			{@const { name } = suggestion}
			<li class="panel-row">
				<div>
					<strong>{name}</strong>
					<span class="note">
						{#if suggestion.author !== ''}by {suggestion.author},{/if}
						installed {suggestion.installed_version || 'version unknown'}
					</span>
					{#if suggestion.source !== ''}<div class="note">{suggestion.source}</div>{/if}
				</div>
				{#each optionsOf(suggestion, picks.get(name)) as option (option.mod_id)}
					<div class="option">
						<label>
							<input
								type="checkbox"
								checked={choices.get(name) === option.mod_id}
								disabled={locked}
								onchange={() => (choices = toggleChoice(choices, name, option.mod_id))}
							/>
							<span>
								{option.reason === 'picked' ? 'Link to' : 'Looks like'}
								<strong>{option.name}</strong> on the Forge
								<span class="note">
									by {option.author}, {versionText(option.latest_version)}
									({reasonText(option)})
								</span>
							</span>
						</label>
						<a
							href={option.detail_url}
							target="_blank"
							rel="noreferrer"
							aria-label={`Open the Forge page of ${option.name}`}>Forge page</a
						>
					</div>
				{/each}
				<div class="choices">
					{#if suggestion.candidates.length > 0}
						<button
							type="button"
							class="btn-sm"
							aria-label={`Not this mod: ${name}`}
							disabled={locked}
							onclick={() => void decline(name)}
						>
							Not this mod
						</button>
					{/if}
					<button
						type="button"
						class="btn-sm"
						aria-label={`Another mod for ${name}`}
						aria-expanded={searching === name}
						disabled={locked}
						onclick={() => toggleSearch(name)}
					>
						Another mod…
					</button>
				</div>
				{#if searching === name}
					<input
						type="text"
						aria-label={`Search the Forge for ${name}`}
						placeholder="Search by mod name or author"
						bind:value={search}
					/>
					{#each results as entry (entry.mod.id)}
						<button
							type="button"
							class="btn-sm result"
							disabled={locked}
							onclick={() => pick(name, entry)}
						>
							<strong>{entry.mod.name}</strong>
							<span class="note">
								by {entry.mod.author}, {versionText(entry.latest_version?.version ?? '')}
							</span>
						</button>
					{:else}
						{#if search.trim() !== ''}
							<p class="note">No mod on the Forge matches this search.</p>
						{/if}
					{/each}
				{/if}
			</li>
		{/each}
	</ul>
	{#if error !== ''}
		<p class="error-text">{error}</p>
	{/if}

	{#snippet actions()}
		<button
			type="button"
			class="btn-primary"
			disabled={locked || links.length === 0}
			onclick={() => void link()}
		>
			{linking ? 'Linking…' : linkButtonText(links.length)}
		</button>
	{/snippet}
</Dialog>

<style>
	p {
		margin: 0 0 var(--space-3);
	}

	.mods {
		list-style: none;
		padding: 0;
		margin: var(--space-3) 0;
		max-height: 45vh;
		overflow: auto;
	}

	li {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		padding: var(--space-3);
		overflow-wrap: anywhere;
	}

	.option {
		display: flex;
		align-items: baseline;
		justify-content: space-between;
		gap: var(--space-3);
	}

	.option a {
		flex: none;
	}

	label {
		display: flex;
		align-items: baseline;
		gap: var(--space-2);
		cursor: pointer;
	}

	.choices {
		display: flex;
		gap: var(--space-2);
	}

	.result {
		height: auto;
		padding: var(--space-1) var(--space-2);
		text-align: left;
	}
</style>
