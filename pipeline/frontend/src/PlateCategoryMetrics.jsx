const percent = (value) => `${(value * 100).toFixed(2)}%`;
const reasonLabels = {
  not_decisively_reviewed: "unclear or unreviewed",
  unsupported_prediction: "unsupported predicted category",
  missing_correct_label: "incorrect review missing its corrected category",
  unsupported_correct_label: "unsupported corrected category",
  conflicting_review: "verdict conflicts with the corrected category",
};

export default function PlateCategoryMetrics({ metrics, downloadUrl }) {
  if (!metrics) return null;
  const peak = Math.max(1, ...metrics.confusion_matrix.flat());
  return <section className="panel category-metrics" aria-label="Plate category classification metrics">
    <div className="category-metrics-heading"><div><div className="eyebrow">FOUR-CLASS PLATE EVALUATION</div><h3>Precision, recall & F1</h3></div><a className="csv-download" href={downloadUrl}>Download category metrics CSV</a></div>
    <p>{metrics.evaluated} labeled predictions included · {metrics.excluded_total} excluded · {metrics.total_predictions} final category predictions in this run/model selection.</p>
    <p>TRUE uses the predicted category as ground truth. FALSE requires a different corrected category. Attempts and missing/unknown predictions are excluded. These scores measure reviewed category classification, not plate detection recall.</p>
    {metrics.excluded_total > 0 && <p className="category-exclusions" role="status">Excluded: {Object.entries(metrics.excluded).map(([reason, count]) => `${count} ${reasonLabels[reason] || reason}`).join(" · ")}. Update the affected reviews to include them.</p>}
    {metrics.evaluated === 0 && <p>No usable labeled category predictions yet. Review predictions to populate these metrics.</p>}
    <div className="table-scroll"><table><caption>Per-category scores · values with a zero denominator are reported as 0</caption><thead><tr><th scope="col">Category</th><th scope="col">TP</th><th scope="col">FP</th><th scope="col">FN</th><th scope="col">Support</th><th scope="col">Precision</th><th scope="col">Recall</th><th scope="col">F1</th></tr></thead><tbody>
      {metrics.labels.map((category) => { const m = metrics.classes[category]; return <tr key={category}><th scope="row">{category}</th><td>{m.tp}</td><td>{m.fp}</td><td>{m.fn}</td><td>{m.support}</td><td>{percent(m.precision)}</td><td>{percent(m.recall)}</td><td>{percent(m.f1)}</td></tr>; })}
      {[['macro', 'Macro · all four classes'], ['weighted', 'Weighted · by support'], ['micro', 'Micro · all labeled predictions']].map(([key, name]) => <tr key={key}><th scope="row" colSpan="4">{name}</th><td>{metrics.evaluated}</td><td>{percent(metrics[key].precision)}</td><td>{percent(metrics[key].recall)}</td><td>{percent(metrics[key].f1)}</td></tr>)}
    </tbody></table></div>
    <div className="table-scroll category-confusion"><table><caption>Confusion matrix · rows = actual category · columns = predicted category</caption><thead><tr><th scope="col">Actual ↓ / Predicted →</th>{metrics.labels.map((label) => <th scope="col" key={label}>{label}</th>)}</tr></thead><tbody>{metrics.labels.map((actual, i) => <tr key={actual}><th scope="row">{actual}</th>{metrics.labels.map((predicted, j) => { const count = metrics.confusion_matrix[i][j]; return <td key={predicted} style={{ backgroundColor: `rgba(37, 99, 235, ${0.04 + 0.2 * count / peak})` }}><span aria-label={`${actual} actual, ${predicted} predicted: ${count}`}>{count}</span></td>; })}</tr>)}</tbody></table></div>
    <p>Support = actual labeled examples. Precision = TP / (TP + FP); recall = TP / (TP + FN); F1 = 2TP / (2TP + FP + FN). Macro includes all four classes, including classes with no examples.</p>
    <p>The main CSV includes ground_truth_label and aggregate scores for each included row’s predicted class. The category CSV has four rows with TP/FP/FN/TN, scores and predicted_* confusion counts. Scores are fractions from 0 to 1; recompute from labeled rows when combining exports from different runs.</p>
  </section>;
}
