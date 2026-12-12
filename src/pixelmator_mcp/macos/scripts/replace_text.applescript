use AppleScript version "2.4"
use scripting additions

using terms from application id "com.pixelmatorteam.pixelmator.x"
on run argv
	set appPath to item 1 of argv
	set documentPath to item 2 of argv
	set newText to item 3 of argv
	set pathLength to (item 4 of argv) as integer
	set layerPath to {}
	repeat with indexValue from 1 to pathLength
		set end of layerPath to item (indexValue + 4) of argv
	end repeat
	set appLocation to (POSIX file appPath) as alias
	set documentFile to POSIX file documentPath
	set targetDocument to missing value

	tell application appLocation
		try
			set targetDocument to open documentFile
			set targetLayer to my layerAtPath(targetDocument, layerPath, 1)
			try
				set text content of targetLayer to newText
			on error
				error "NOT_TEXT_LAYER: the selected layer does not expose text content" number -2700
			end try
			set verifiedText to text content of targetLayer as text
			considering case
				if verifiedText is not newText then error "TEXT_VERIFY_FAILED: Pixelmator Pro did not retain the replacement text" number -2700
			end considering
			save targetDocument
			close targetDocument saving no
			return "OK"
		on error errorMessage number errorNumber
			if targetDocument is not missing value then
				try
					close targetDocument saving no
				end try
			end if
			error errorMessage number errorNumber
		end try
	end tell
end run

on layerAtPath(containerRef, pathItems, depthValue)
	set wantedName to item depthValue of pathItems as text
	set matches to {}
	try
		set candidateLayers to layers of containerRef
	on error
		error "LAYER_NOT_FOUND: the requested parent layer has no child layers" number -2700
	end try
	repeat with candidateItem in candidateLayers
		set candidateLayer to contents of candidateItem
		try
			considering case
				if (name of candidateLayer as text) is wantedName then set end of matches to candidateLayer
			end considering
		end try
	end repeat
	if (count of matches) is 0 then error "LAYER_NOT_FOUND: no layer matches the requested path component" number -2700
	if (count of matches) > 1 then error "AMBIGUOUS_LAYER: more than one sibling has the requested name" number -2700
	set chosenLayer to item 1 of matches
	if depthValue < (count of pathItems) then return my layerAtPath(chosenLayer, pathItems, depthValue + 1)
	return chosenLayer
end layerAtPath
end using terms from
