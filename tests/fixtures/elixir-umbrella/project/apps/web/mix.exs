defmodule Web.MixProject do
  use Mix.Project

  def project, do: [app: :web, version: "0.1.0", lockfile: "../../mix.lock", deps: deps()]

  defp deps do
    [
      {:phoenix, "~> 1.7.0"},
      {:core, in_umbrella: true},
      {:acme_pay, "~> 2.0", organization: "acme"},
      {:tracer, git: "https://git.acme.example/tracer.git", tag: "v0.4.0"} # ours
    ]
  end
end
