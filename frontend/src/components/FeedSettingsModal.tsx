import { useState, useEffect } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { feedsApi } from '../services/api';
import { WHISPER_LANGUAGES } from '../constants/whisperLanguages';
import ModalShell from './ModalShell';
import { CloseIcon } from './icons';
import type { Feed, FeedSettingsUpdate, PromoAction } from '../types';

interface FeedSettingsModalProps {
  feed: Feed;
  isOpen: boolean;
  onClose: () => void;
  autoWhitelistGlobalDefault?: boolean;
  llmChapterFallbackGlobalDefault?: boolean;
  selfPromoGlobalDefault?: PromoAction;
  crossPromoGlobalDefault?: PromoAction;
  episodeDescriptionView?: 'source' | 'podly';
  onEpisodeDescriptionViewChange?: (view: 'source' | 'podly') => void;
}

const DEFAULT_FILTER_STRINGS = 'sponsor,advertisement,ad break,promo,brought to you by';
const AD_DETECTION_HINT_MAX_CHARS = 500;

type PromoOverride = 'inherit' | PromoAction;

const promoOverride = (value: PromoAction | null | undefined): PromoOverride =>
  value ?? 'inherit';

const promoDefaultLabel = (value: PromoAction | undefined) =>
  value === undefined ? 'Unknown' : value === 'cut' ? 'Cut' : 'Keep';

export default function FeedSettingsModal({
  feed,
  isOpen,
  onClose,
  autoWhitelistGlobalDefault,
  llmChapterFallbackGlobalDefault,
  selfPromoGlobalDefault,
  crossPromoGlobalDefault,
  episodeDescriptionView = 'source',
  onEpisodeDescriptionViewChange,
}: FeedSettingsModalProps) {
  const queryClient = useQueryClient();

  const [strategy, setStrategy] = useState<'llm' | 'chapter' | 'chapter_insert'>(
    feed.ad_detection_strategy || 'llm'
  );
  const [filterStrings, setFilterStrings] = useState(
    feed.chapter_filter_strings || DEFAULT_FILTER_STRINGS
  );
  const [chapterFallbackOverride, setChapterFallbackOverride] = useState<
    'inherit' | 'on' | 'off'
  >(
    feed.enable_llm_chapter_fallback_tagging === true
      ? 'on'
      : feed.enable_llm_chapter_fallback_tagging === false
        ? 'off'
        : 'inherit'
  );
  const [autoWhitelistOverride, setAutoWhitelistOverride] = useState<'inherit' | 'on' | 'off'>(
    feed.auto_whitelist_new_episodes_override === true
      ? 'on'
      : feed.auto_whitelist_new_episodes_override === false
        ? 'off'
        : 'inherit'
  );
  const [titleExcludeStrings, setTitleExcludeStrings] = useState(
    feed.episode_title_exclude_strings ?? ''
  );
  const [languageOverride, setLanguageOverride] = useState(feed.language ?? '');
  const [selfPromoOverride, setSelfPromoOverride] = useState<PromoOverride>(
    promoOverride(feed.self_promo_action)
  );
  const [crossPromoOverride, setCrossPromoOverride] = useState<PromoOverride>(
    promoOverride(feed.cross_promo_action)
  );
  const [adDetectionHint, setAdDetectionHint] = useState(feed.ad_detection_hint ?? '');

  useEffect(() => {
    setStrategy(feed.ad_detection_strategy || 'llm');
    setFilterStrings(feed.chapter_filter_strings || DEFAULT_FILTER_STRINGS);
    setChapterFallbackOverride(
      feed.enable_llm_chapter_fallback_tagging === true
        ? 'on'
        : feed.enable_llm_chapter_fallback_tagging === false
          ? 'off'
          : 'inherit'
    );
    setAutoWhitelistOverride(
      feed.auto_whitelist_new_episodes_override === true
        ? 'on'
        : feed.auto_whitelist_new_episodes_override === false
          ? 'off'
          : 'inherit'
    );
    setTitleExcludeStrings(feed.episode_title_exclude_strings ?? '');
    setLanguageOverride(feed.language ?? '');
    setSelfPromoOverride(promoOverride(feed.self_promo_action));
    setCrossPromoOverride(promoOverride(feed.cross_promo_action));
    setAdDetectionHint(feed.ad_detection_hint ?? '');
  }, [feed, llmChapterFallbackGlobalDefault]);

  const updateMutation = useMutation({
    mutationFn: (settings: FeedSettingsUpdate) =>
      feedsApi.updateFeedSettings(feed.id, settings),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['feeds'] });
      onClose();
    },
  });

  const currentStrategy = feed.ad_detection_strategy || 'llm';
  const currentFilterStrings = feed.chapter_filter_strings || DEFAULT_FILTER_STRINGS;
  const currentChapterFallbackOverride =
    feed.enable_llm_chapter_fallback_tagging === true
      ? 'on'
      : feed.enable_llm_chapter_fallback_tagging === false
        ? 'off'
        : 'inherit';
  const currentAutoWhitelistOverride =
    feed.auto_whitelist_new_episodes_override === true
      ? 'on'
      : feed.auto_whitelist_new_episodes_override === false
        ? 'off'
        : 'inherit';
  const currentTitleExcludeStrings = feed.episode_title_exclude_strings ?? '';
  const currentLanguageOverride = feed.language ?? '';

  const handleSave = () => {
    const settings: FeedSettingsUpdate = {};

    if (strategy !== currentStrategy) {
      settings.ad_detection_strategy = strategy;
    }

    if (strategy === 'chapter' && filterStrings !== currentFilterStrings) {
      settings.chapter_filter_strings = filterStrings || null;
    }

    if (
      strategy !== 'chapter_insert' &&
      chapterFallbackOverride !== currentChapterFallbackOverride
    ) {
      settings.enable_llm_chapter_fallback_tagging =
        chapterFallbackOverride === 'inherit'
          ? null
          : chapterFallbackOverride === 'on';
    }

    if (autoWhitelistOverride !== currentAutoWhitelistOverride) {
      settings.auto_whitelist_new_episodes_override =
        autoWhitelistOverride === 'inherit' ? null : autoWhitelistOverride === 'on';
    }

    if (titleExcludeStrings.trim() !== currentTitleExcludeStrings) {
      settings.episode_title_exclude_strings = titleExcludeStrings.trim() || null;
    }

    if (languageOverride !== currentLanguageOverride) {
      settings.language = languageOverride === '' ? null : languageOverride;
    }

    if (selfPromoOverride !== promoOverride(feed.self_promo_action)) {
      settings.self_promo_action =
        selfPromoOverride === 'inherit' ? null : selfPromoOverride;
    }

    if (crossPromoOverride !== promoOverride(feed.cross_promo_action)) {
      settings.cross_promo_action =
        crossPromoOverride === 'inherit' ? null : crossPromoOverride;
    }

    if (adDetectionHint.trim() !== (feed.ad_detection_hint ?? '')) {
      settings.ad_detection_hint = adDetectionHint.trim() || null;
    }

    if (Object.keys(settings).length === 0) {
      onClose();
      return;
    }

    updateMutation.mutate(settings);
  };

  const autoWhitelistDefaultLabel =
    autoWhitelistGlobalDefault === undefined
      ? 'Unknown'
      : autoWhitelistGlobalDefault
        ? 'On'
        : 'Off';
  const chapterFallbackGlobalDefaultLabel =
    llmChapterFallbackGlobalDefault === undefined
      ? 'Unknown'
      : llmChapterFallbackGlobalDefault
        ? 'On'
        : 'Off';
  const isChapterFallbackLocked = strategy === 'chapter_insert';

  return (
    <ModalShell
      isOpen={isOpen}
      onClose={onClose}
      panelClassName="flex max-h-[calc(100dvh-2rem)] w-full max-w-md flex-col bg-surface rounded-lg border border-gray-200 shadow-lg overflow-hidden"
    >
        <div className="flex items-start justify-between gap-4 px-5 py-4 border-b border-gray-200">
          <div>
            <h2 className="text-base font-semibold text-gray-900">Feed Settings</h2>
            <p className="text-sm text-gray-600 mt-1">
              Settings for "{feed.title}"
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="btn btn-ghost btn-icon btn-sm"
          >
            <CloseIcon className="h-5 w-5" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 py-4 space-y-4">
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Ad Detection Strategy
            </label>
            <select
              value={strategy}
              onChange={(e) =>
                setStrategy(e.target.value as 'llm' | 'chapter' | 'chapter_insert')
              }
              className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
            >
              <option value="llm">LLM (AI-based)</option>
              <option value="chapter">Chapter-based</option>
              <option value="chapter_insert">
                Chapter insertion only (no ad removal)
              </option>
            </select>
            <p className="text-xs text-gray-500 mt-1">
              {strategy === 'llm'
                ? 'Uses AI transcription and classification to detect ads'
                : strategy === 'chapter'
                  ? 'Removes chapters matching filter strings (requires chapter metadata). Uses CBR encoding for accurate chapter seeking, instead of the default VBR.'
                  : 'Preserves audio and only inserts chapter metadata into the processed file/output description.'}
            </p>

            {strategy === 'chapter' && (
              <div className="mt-3 ml-3 pl-3 border-l-2 border-gray-200">
                <label className="block text-xs text-gray-600 mb-1">
                  Filter Strings
                </label>
                <textarea
                  value={filterStrings}
                  onChange={(e) => setFilterStrings(e.target.value)}
                  placeholder="sponsor,advertisement,ad break"
                  rows={3}
                  className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
                />
                <p className="text-xs text-gray-500 mt-1">
                  Comma-separated list. Chapters containing any of these will be removed (case-insensitive).
                </p>
              </div>
            )}
          </div>

          {strategy === 'llm' && (
            <div className="space-y-4">
              <div>
                <label
                  htmlFor="feed-cross-promo-action"
                  className="block text-sm font-medium text-gray-700 mb-2"
                >
                  Promos for other shows
                </label>
                <select
                  id="feed-cross-promo-action"
                  value={crossPromoOverride}
                  onChange={(e) => setCrossPromoOverride(e.target.value as PromoOverride)}
                  className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
                >
                  <option value="inherit">
                    Use global setting ({promoDefaultLabel(crossPromoGlobalDefault)})
                  </option>
                  <option value="cut">Cut</option>
                  <option value="keep">Keep</option>
                </select>
                <p className="text-xs text-gray-500 mt-1">
                  Trailers and promos for any other podcast, including the hosts' other shows.
                </p>
              </div>

              <div>
                <label
                  htmlFor="feed-self-promo-action"
                  className="block text-sm font-medium text-gray-700 mb-2"
                >
                  The show's own promotion
                </label>
                <select
                  id="feed-self-promo-action"
                  value={selfPromoOverride}
                  onChange={(e) => setSelfPromoOverride(e.target.value as PromoOverride)}
                  className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
                >
                  <option value="inherit">
                    Use global setting ({promoDefaultLabel(selfPromoGlobalDefault)})
                  </option>
                  <option value="cut">Cut</option>
                  <option value="keep">Keep</option>
                </select>
                <p className="text-xs text-gray-500 mt-1">
                  Patreon and membership plugs, merch, tour dates and end credits.
                  Paid sponsor reads are always cut.
                </p>
              </div>

              <div>
                <label
                  htmlFor="feed-ad-detection-hint"
                  className="block text-sm font-medium text-gray-700 mb-2"
                >
                  Notes for ad detection
                </label>
                <textarea
                  id="feed-ad-detection-hint"
                  value={adDetectionHint}
                  onChange={(e) => setAdDetectionHint(e.target.value)}
                  maxLength={AD_DETECTION_HINT_MAX_CHARS}
                  rows={3}
                  placeholder="e.g. The hosts review gadgets they buy themselves; product talk is not an ad."
                  className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
                />
                <p className="text-xs text-gray-500 mt-1">
                  Added to the ad detection prompt for this show.{' '}
                  {adDetectionHint.length}/{AD_DETECTION_HINT_MAX_CHARS}
                </p>
              </div>
            </div>
          )}

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Transcription language
            </label>
            <select
              value={languageOverride}
              onChange={(e) => setLanguageOverride(e.target.value)}
              className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
            >
              <option value="">Use global setting</option>
              {WHISPER_LANGUAGES.map((lang) => (
                <option key={lang.code} value={lang.code}>
                  {lang.name}
                </option>
              ))}
            </select>
            <p className="text-xs text-gray-500 mt-1">
              Overrides the global Whisper language setting for this feed.
            </p>
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Auto-whitelist new episodes
            </label>
            <select
              value={autoWhitelistOverride}
              onChange={(e) =>
                setAutoWhitelistOverride(e.target.value as 'inherit' | 'on' | 'off')
              }
              className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200 disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-500"
            >
              <option value="inherit">
                Use global setting ({autoWhitelistDefaultLabel})
              </option>
              <option value="on">On</option>
              <option value="off">Off</option>
            </select>
            <p className="text-xs text-gray-500 mt-1">
              Overrides the global setting for this feed.
            </p>
            <div className="mt-3 ml-3 pl-3 border-l-2 border-gray-200">
              <label className="block text-xs text-gray-600 mb-1">
                Skip episodes whose title contains
              </label>
              <textarea
                value={titleExcludeStrings}
                onChange={(e) => setTitleExcludeStrings(e.target.value)}
                placeholder="bonus,trailer*,*(rerun)"
                rows={2}
                className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
              />
              <p className="text-xs text-gray-500 mt-1">
                Comma-separated, case-insensitive. A phrase matches anywhere in
                the title; use * as a wildcard to match the whole title
                (trailer* = starts with, *rerun = ends with). Matching new
                episodes are never auto-whitelisted and are left out of the
                Podly feed. You can still whitelist one by hand.
              </p>
            </div>
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              LLM-Based chapter tagging
            </label>
            <select
              value={isChapterFallbackLocked ? 'on' : chapterFallbackOverride}
              disabled={isChapterFallbackLocked}
              onChange={(e) =>
                setChapterFallbackOverride(
                  e.target.value as 'inherit' | 'on' | 'off'
                )
              }
              className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200 disabled:cursor-not-allowed disabled:bg-gray-100 disabled:text-gray-500"
            >
              <option value="inherit">
                Use global setting ({chapterFallbackGlobalDefaultLabel})
              </option>
              <option value="on">On</option>
              <option value="off">Off</option>
            </select>
            <p className="text-xs text-gray-500 mt-1">
              Preserves embedded chapters when available, otherwise falls back
              to description or transcript-derived chapters during LLM
              processing.
            </p>
            {isChapterFallbackLocked && (
              <p className="text-xs text-blue-700 mt-2">
                Chapter insertion mode requires chapter fallback tagging, so
                this setting is locked on.
              </p>
            )}
          </div>

          <div className="border-t border-gray-200" />

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Episode description preview
            </label>
            <select
              value={episodeDescriptionView}
              onChange={(e) =>
                onEpisodeDescriptionViewChange?.(
                  e.target.value as 'source' | 'podly'
                )
              }
              className="w-full rounded-lg border border-gray-300 bg-surface px-3 py-2 text-sm text-gray-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-200"
            >
              <option value="source">Source description</option>
              <option value="podly">Podly description preview</option>
            </select>
            <p className="text-xs text-gray-500 mt-1">
              Uses the same composed description as the Podly RSS feed (source
              description + Podly chapters). This affects only the UI preview
              and does not change source RSS content.
            </p>
          </div>

          {updateMutation.isError && (
            <div className="p-3 bg-red-50 border border-red-200 rounded-lg">
              <p className="text-sm text-red-700">
                Failed to save settings. Please try again.
              </p>
            </div>
          )}
        </div>

        <div className="flex justify-end gap-3 px-5 py-4 border-t border-gray-200 bg-gray-50">
          <button
            type="button"
            onClick={onClose}
            className="btn btn-secondary"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={handleSave}
            disabled={updateMutation.isPending}
            className="btn btn-primary"
          >
            {updateMutation.isPending ? 'Saving...' : 'Save'}
          </button>
        </div>
    </ModalShell>
  );
}
