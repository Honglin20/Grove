# Two-bit classifier

Keep the encoder output and head input at width two. No feature may read the label.
Route feature extraction to model/encoder and parameter initialization to model/head.
The evaluator owns training and the validation grid. Change neither.
