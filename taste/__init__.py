"""Learn one photographer's keeper taste from what they actually delivered.

``labels``  mines past exports into per-show delivered / not-delivered labels.
``embed``   caches CLIP embeddings per show.
``model``   fits the ranker (numpy only at inference).
``rank``    scores one new show for the Gallery's 我的口味 sort.
``replay``  walk-forward evaluation: train on past shows, rank the next one.
"""
