export interface SynthesizedIdea {
  idea_id: string;
  title: string;
  description: string;
  key_risks: string[];
  feasibility_notes: string[];
  action_plan: string[];
  priority_rank: number;
}

export interface SynthesisOutput {
  summary: string;
  recommended_ideas: SynthesizedIdea[];
  next_steps: string[];
  confidence_notes: string | null;
}
