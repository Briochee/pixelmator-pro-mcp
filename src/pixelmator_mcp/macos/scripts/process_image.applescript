use AppleScript version "2.4"
use framework "Foundation"
use scripting additions

using terms from application id "com.pixelmatorteam.pixelmator.x"
on run argv
	set appPath to item 1 of argv
	set documentPath to item 2 of argv
	set outputPath to item 3 of argv
	set outputFormat to item 4 of argv
	set editCount to (item 5 of argv) as integer
	set appLocation to (POSIX file appPath) as alias
	set documentFile to POSIX file documentPath
	set outputFile to POSIX file outputPath
	set targetDocument to missing value
	set cursorValue to 6

	tell application appLocation
		try
			set targetDocument to open documentFile
			repeat with editIndex from 1 to editCount
				set operationName to item cursorValue of argv
				set cursorValue to cursorValue + 1
				if operationName is "resize" then
					set targetWidth to (item cursorValue of argv) as integer
					set targetHeight to (item (cursorValue + 1) of argv) as integer
					set algorithmName to item (cursorValue + 2) of argv
					set cursorValue to cursorValue + 3
					if algorithmName is "bilinear" then
						resize image targetDocument width targetWidth height targetHeight algorithm bilinear
					else if algorithmName is "nearest" then
						resize image targetDocument width targetWidth height targetHeight algorithm nearest
					else if algorithmName is "ml super resolution" then
						resize image targetDocument width targetWidth height targetHeight algorithm ml super resolution
					else
						resize image targetDocument width targetWidth height targetHeight algorithm lanczos
					end if
				else if operationName is "replace_text" then
					set pathLength to (item cursorValue of argv) as integer
					set cursorValue to cursorValue + 1
					set layerPath to {}
					repeat with pathIndex from 1 to pathLength
						set end of layerPath to item cursorValue of argv
						set cursorValue to cursorValue + 1
					end repeat
					set newText to item cursorValue of argv
					set cursorValue to cursorValue + 1
					set targetLayer to my layerAtPath(targetDocument, layerPath, 1)
					try
						set text content of targetLayer to newText
					on error
						error "NOT_TEXT_LAYER: the selected layer does not expose text content" number -2700
					end try
					considering case
						if (text content of targetLayer as text) is not newText then error "TEXT_VERIFY_FAILED: Pixelmator Pro did not retain the replacement text" number -2700
					end considering
				else
					error "UNSUPPORTED_EDIT: unknown edit operation" number -2700
				end if
			end repeat
			if outputFormat is "jpeg" then
				export targetDocument to outputFile as JPEG
			else if outputFormat is "tiff" then
				export targetDocument to outputFile as TIFF
			else
				export targetDocument to outputFile as PNG
			end if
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
